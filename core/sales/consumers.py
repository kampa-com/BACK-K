import logging
from channels.generic.websocket import AsyncJsonWebsocketConsumer

logger = logging.getLogger(__name__)


class PrinterConsumer(AsyncJsonWebsocketConsumer):
    """
    WebSocket Consumer for receipt printing Desktop Agent.
    Requires authenticated user (checked by JWTAuthMiddleware).
    Connects Desktop Agent to user-specific channel `user_{user.id}`
    and company-specific channel `company_{company.id}`.
    """

    async def connect(self):
        user = self.scope.get('user')

        if not user or user.is_anonymous or not user.is_authenticated:
            logger.warning("Rejected unauthenticated WebSocket connection attempt.")
            await self.close(code=4001)
            return

        self.user_group = f"user_{user.id}"
        self.groups_to_join = [self.user_group]

        if hasattr(user, 'company') and user.company:
            self.company_group = f"company_{user.company.id}"
            self.groups_to_join.append(self.company_group)

        # Join groups
        for group in self.groups_to_join:
            await self.channel_layer.group_add(group, self.channel_name)

        # Если клиент прислал токен подпротоколом, его обязательно надо выбрать
        # в ответе: браузер рвёт соединение, когда сервер не подтвердил ни один
        # из предложенных подпротоколов.
        await self.accept(self.scope.get('jwt_subprotocol'))

        logger.info(f"Desktop Agent connected for user ID {user.id} ({user.email}).")

        # Send welcome message to client
        await self.send_json({
            "type": "connection_established",
            "status": "connected",
            "user_id": user.id,
            "cashier_name": user.get_full_name() or user.email,
            "message": "Успешное подключение к серверу печати чеков."
        })

    async def disconnect(self, close_code):
        user = self.scope.get('user')
        if hasattr(self, 'groups_to_join'):
            for group in self.groups_to_join:
                await self.channel_layer.group_discard(group, self.channel_name)
        if user and not user.is_anonymous:
            logger.info(f"Desktop Agent disconnected for user ID {user.id} (code {close_code}).")

    async def receive_json(self, content):
        """
        Handle incoming messages from Desktop Agent (e.g., ping/pong or status reports).
        """
        action = content.get("action") or content.get("type")
        if action == "ping":
            await self.send_json({"type": "pong"})
        elif action == "status":
            await self.send_json({
                "type": "status_response",
                "status": "online",
                "active_user_id": self.scope['user'].id
            })

    async def print_receipt(self, event):
        """
        Handler for `print_receipt` event dispatched by backend channel layer.
        Prevents sending duplicate receipt events for the same sale over a single connection.
        """
        sale_data = event.get("sale_data", {})
        sale_id = sale_data.get("sale_id") or sale_data.get("number")
        
        if sale_id:
            import time
            now = time.time()
            if not hasattr(self, '_recent_sales'):
                self._recent_sales = {}
            # Filter out entries older than 30s
            self._recent_sales = {k: v for k, v in self._recent_sales.items() if now - v < 30}
            if sale_id in self._recent_sales:
                logger.debug(f"Skipping duplicate broadcast for sale {sale_id} on socket {self.channel_name}")
                return
            self._recent_sales[sale_id] = now

        await self.send_json({
            "type": "print_receipt",
            "receipt_text": event.get("receipt_text", ""),
            "sale_data": sale_data,
            "created_at": event.get("created_at", "")
        })
