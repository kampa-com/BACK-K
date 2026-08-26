"""WebSocket печати чеков: JWT-авторизация сокета и рассылка в группы."""
from channels.testing import WebsocketCommunicator
from django.test import TransactionTestCase
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import User
from companies.models import Company
from sales.auth_middleware import JWTAuthMiddleware
from sales.routing import websocket_urlpatterns

from channels.routing import URLRouter


def build_application():
    return JWTAuthMiddleware(URLRouter(websocket_urlpatterns))


def token_for(user):
    token = AccessToken.for_user(user)
    token['token_version'] = user.token_version
    return str(token)


class PrinterWebSocketTests(TransactionTestCase):
    """TransactionTestCase: у consumer'а свой поток, обычный atomic его не видит."""

    def setUp(self):
        self.company = Company.objects.create(name='WS Co')
        self.cashier = User.objects.create_user(
            email='ws-cashier@example.com', password='testpass123',
            first_name='WS', last_name='Cashier', role='cashier', company=self.company,
        )
        self.application = build_application()

    async def _connect(self, path='/ws/print/', **kwargs):
        communicator = WebsocketCommunicator(self.application, path, **kwargs)
        connected, _ = await communicator.connect()
        return communicator, connected

    async def test_valid_token_in_query_string_connects(self):
        communicator, connected = await self._connect(
            f'/ws/print/?token={token_for(self.cashier)}'
        )
        self.assertTrue(connected)

        welcome = await communicator.receive_json_from()
        self.assertEqual(welcome['type'], 'connection_established')
        self.assertEqual(welcome['user_id'], self.cashier.id)
        await communicator.disconnect()

    async def test_valid_token_in_subprotocol_connects(self):
        """Браузерный способ: токен в Sec-WebSocket-Protocol, а не в URL.

        В query-строке JWT оседает в логах прокси и в истории соединений;
        своего заголовка Authorization у WebSocket из браузера нет.
        """
        communicator, connected = await self._connect(
            '/ws/print/',
            subprotocols=['kampa-jwt', token_for(self.cashier)],
        )
        self.assertTrue(connected)

        welcome = await communicator.receive_json_from()
        self.assertEqual(welcome['user_id'], self.cashier.id)
        await communicator.disconnect()

    async def test_subprotocol_without_token_is_rejected(self):
        communicator, connected = await self._connect(
            '/ws/print/', subprotocols=['kampa-jwt'],
        )
        self.assertFalse(connected)
        await communicator.disconnect()

    async def test_garbage_token_in_subprotocol_is_rejected(self):
        communicator, connected = await self._connect(
            '/ws/print/', subprotocols=['kampa-jwt', 'not-a-jwt'],
        )
        self.assertFalse(connected)
        await communicator.disconnect()

    async def test_valid_token_in_authorization_header_connects(self):
        communicator, connected = await self._connect(
            '/ws/print/',
            headers=[(b'authorization', f'Bearer {token_for(self.cashier)}'.encode())],
        )
        self.assertTrue(connected)
        await communicator.receive_json_from()
        await communicator.disconnect()

    async def test_connection_without_token_is_rejected(self):
        communicator, connected = await self._connect('/ws/print/')

        self.assertFalse(connected)
        await communicator.disconnect()

    async def test_garbage_token_is_rejected(self):
        communicator, connected = await self._connect('/ws/print/?token=not-a-jwt')

        self.assertFalse(connected)
        await communicator.disconnect()

    async def test_malformed_authorization_header_is_ignored(self):
        communicator, connected = await self._connect(
            '/ws/print/', headers=[(b'authorization', b'Basic something')],
        )

        self.assertFalse(connected)
        await communicator.disconnect()

    async def test_stale_token_version_is_rejected(self):
        stale_token = token_for(self.cashier)
        await User.objects.filter(id=self.cashier.id).aupdate(token_version=99)

        communicator, connected = await self._connect(f'/ws/print/?token={stale_token}')

        self.assertFalse(connected)
        await communicator.disconnect()

    async def test_blocked_company_cannot_connect(self):
        await Company.objects.filter(id=self.company.id).aupdate(is_active=False)

        communicator, connected = await self._connect(
            f'/ws/print/?token={token_for(self.cashier)}'
        )

        self.assertFalse(connected)
        await communicator.disconnect()

    async def test_ping_and_status_commands(self):
        communicator, _ = await self._connect(f'/ws/print/?token={token_for(self.cashier)}')
        await communicator.receive_json_from()

        await communicator.send_json_to({'action': 'ping'})
        self.assertEqual((await communicator.receive_json_from())['type'], 'pong')

        await communicator.send_json_to({'action': 'status'})
        status_response = await communicator.receive_json_from()
        self.assertEqual(status_response['status'], 'online')
        self.assertEqual(status_response['active_user_id'], self.cashier.id)

        await communicator.disconnect()

    async def test_unknown_command_is_silently_ignored(self):
        communicator, _ = await self._connect(f'/ws/print/?token={token_for(self.cashier)}')
        await communicator.receive_json_from()

        await communicator.send_json_to({'action': 'что-то-своё'})

        self.assertTrue(await communicator.receive_nothing(timeout=0.2))
        await communicator.disconnect()

    async def test_receipt_is_broadcast_once_per_sale(self):
        from channels.layers import get_channel_layer

        communicator, _ = await self._connect(f'/ws/print/?token={token_for(self.cashier)}')
        await communicator.receive_json_from()

        event = {
            'type': 'print_receipt',
            'receipt_text': 'ЧЕК №1',
            'sale_data': {'sale_id': 1, 'number': 'S-000001'},
            'created_at': '2026-05-10T10:00:00',
        }
        channel_layer = get_channel_layer()
        await channel_layer.group_send(f'user_{self.cashier.id}', event)

        receipt = await communicator.receive_json_from()
        self.assertEqual(receipt['type'], 'print_receipt')
        self.assertEqual(receipt['receipt_text'], 'ЧЕК №1')

        # Повторная рассылка того же чека в тот же сокет глушится дедупликацией.
        await channel_layer.group_send(f'user_{self.cashier.id}', event)
        self.assertTrue(await communicator.receive_nothing(timeout=0.2))

        await communicator.disconnect()

    async def test_company_group_also_reaches_the_agent(self):
        from channels.layers import get_channel_layer

        communicator, _ = await self._connect(f'/ws/print/?token={token_for(self.cashier)}')
        await communicator.receive_json_from()

        await get_channel_layer().group_send(f'company_{self.company.id}', {
            'type': 'print_receipt',
            'receipt_text': 'ЧЕК №2',
            'sale_data': {},
            'created_at': '',
        })

        receipt = await communicator.receive_json_from()
        self.assertEqual(receipt['receipt_text'], 'ЧЕК №2')
        await communicator.disconnect()
