"""Внешние базы штрих-кодов: разбор ответов, деградация и кеш.

Сеть замокана целиком: приёмка товара не должна зависеть от чужих сайтов, и
тесты — тем более.
"""
from unittest.mock import Mock, patch

import requests
from django.test import SimpleTestCase, TestCase, override_settings

from products import barcode_lookup as lookup
from products.models import BarcodeCache

BARCODE = '4600000000017'


def response(status_code=200, json_data=None, text='', url=''):
    fake = Mock(spec=['status_code', 'json', 'text', 'url'])
    fake.status_code = status_code
    fake.json = Mock(return_value=json_data if json_data is not None else {})
    if json_data is None:
        fake.json.side_effect = ValueError('not json')
    fake.text = text
    fake.url = url
    return fake


class ProviderParsingTests(SimpleTestCase):
    def _lookup(self, provider, fake_response):
        with patch.object(lookup.BaseProvider, '_get', return_value=fake_response):
            return provider.lookup(BARCODE)

    def test_open_food_facts_reads_russian_name_and_photo(self):
        info = self._lookup(lookup.OpenFoodFactsProvider(), response(json_data={
            'status': 1,
            'product': {
                'product_name_ru': 'Кока-Кола 0.33',
                'product_name': 'Coca-Cola',
                'brands': 'Coca-Cola, TCCC',
                'categories': 'Напитки, Газированные',
                'image_front_url': 'https://img/front.jpg',
            },
        }))

        self.assertEqual(info.name, 'Кока-Кола 0.33')
        self.assertEqual(info.brand, 'Coca-Cola')
        self.assertEqual(info.category, 'Напитки')
        self.assertEqual(info.image_url, 'https://img/front.jpg')
        self.assertEqual(info.source, 'openfoodfacts.org')

    def test_open_food_facts_misses_are_none(self):
        provider = lookup.OpenFoodFactsProvider()

        self.assertIsNone(self._lookup(provider, response(json_data={'status': 0})))
        self.assertIsNone(self._lookup(provider, response(json_data={
            'status': 1, 'product': {'product_name': '   '},
        })))
        self.assertIsNone(self._lookup(provider, response()))  # не JSON
        self.assertIsNone(self._lookup(provider, None))  # сеть недоступна

    def test_open_food_facts_drops_relative_image(self):
        info = self._lookup(lookup.OpenFoodFactsProvider(), response(json_data={
            'status': 1,
            'product': {'product_name': 'Товар', 'image_url': '/media/x.jpg'},
        }))

        self.assertEqual(info.image_url, '')

    def test_upcitemdb_reads_first_item(self):
        info = self._lookup(lookup.UpcItemDbProvider(), response(json_data={
            'items': [{
                'title': 'Кружка керамическая',
                'brand': 'IKEA',
                'category': 'Home > Kitchen > Mugs',
                'images': ['ftp://bad', 'https://img/mug.jpg'],
            }],
        }))

        self.assertEqual(info.name, 'Кружка керамическая')
        self.assertEqual(info.category, 'Mugs')
        self.assertEqual(info.image_url, 'https://img/mug.jpg')

    def test_upcitemdb_misses_are_none(self):
        provider = lookup.UpcItemDbProvider()

        self.assertIsNone(self._lookup(provider, response(json_data={'items': []})))
        self.assertIsNone(self._lookup(provider, response(json_data={'items': [{'title': ' '}]})))
        self.assertIsNone(self._lookup(provider, response()))

    @override_settings(EAN_SEARCH_TOKEN='secret')
    def test_ean_search_reads_name(self):
        info = self._lookup(lookup.EanSearchProvider(), response(json_data=[
            {'name': 'Сок яблочный', 'categoryName': 'Напитки'},
        ]))

        self.assertEqual(info.name, 'Сок яблочный')
        self.assertEqual(info.category, 'Напитки')

    @override_settings(EAN_SEARCH_TOKEN='secret')
    def test_ean_search_misses_are_none(self):
        provider = lookup.EanSearchProvider()

        self.assertIsNone(self._lookup(provider, response(json_data=[{'error': 'not found'}])))
        self.assertIsNone(self._lookup(provider, response(json_data=[])))
        self.assertIsNone(self._lookup(provider, response(json_data={'not': 'a list'})))
        self.assertIsNone(self._lookup(provider, response()))

    def test_ean_search_is_disabled_without_token(self):
        with override_settings(EAN_SEARCH_TOKEN=''):
            self.assertFalse(lookup.EanSearchProvider().enabled)
        with override_settings(EAN_SEARCH_TOKEN='secret'):
            self.assertTrue(lookup.EanSearchProvider().enabled)

    def test_ean13info_parses_product_page(self):
        page = (
            '<html><head>'
            '<meta name="description" content="Виробник Ромашка. Категорія Молочні. ">'
            '<meta property="og:image" content="https://ean13.info/photo.jpg">'
            f'</head><body><h1>Молоко <b>3.2%</b></h1></body></html>'
        )
        info = self._lookup(
            lookup.Ean13InfoProvider(), response(text=page, url=f'https://ean13.info/{BARCODE}.htm')
        )

        self.assertEqual(info.name, 'Молоко 3.2%')
        self.assertEqual(info.brand, 'Ромашка')
        self.assertEqual(info.category, 'Молочні')
        self.assertEqual(info.image_url, 'https://ean13.info/photo.jpg')

    def test_ean13info_misses_are_none(self):
        provider = lookup.Ean13InfoProvider()
        product_url = f'https://ean13.info/{BARCODE}.htm'

        # Промах: сайт не перенаправил на страницу товара.
        self.assertIsNone(
            self._lookup(provider, response(text='<h1>x</h1>', url='https://ean13.info/search'))
        )
        # Есть страница, но нет заголовка.
        self.assertIsNone(self._lookup(provider, response(text='<div/>', url=product_url)))
        # Заглушка «кода нет в базе».
        self.assertIsNone(
            self._lookup(provider, response(text='<h1>Код відсутній</h1>', url=product_url))
        )
        # В заголовке сам штрих-код — это не название.
        self.assertIsNone(
            self._lookup(provider, response(text=f'<h1>{BARCODE}</h1>', url=product_url))
        )

    def test_barcode_list_reads_title(self):
        page = '<h1 class="pageTitle">Чай Ахмад - Штрих-код: 4600000000017</h1>'
        info = self._lookup(lookup.BarcodeListProvider(), response(text=page))

        self.assertEqual(info.name, 'Чай Ахмад')

    def test_barcode_list_falls_back_to_results_table(self):
        page = (
            '<h1 class="pageTitle">Поиск:4600000000017</h1>'
            '<table><tr><td>1</td><td>4600000000017</td><td>Печенье Юбилейное</td>'
            '<td>шт</td><td>5</td></tr></table>'
        )
        info = self._lookup(lookup.BarcodeListProvider(), response(text=page))

        self.assertEqual(info.name, 'Печенье Юбилейное')

    def test_barcode_list_miss_is_none(self):
        page = '<h1 class="pageTitle">Поиск:4600000000017</h1><table></table>'

        self.assertIsNone(self._lookup(lookup.BarcodeListProvider(), response(text=page)))


class HttpLayerTests(SimpleTestCase):
    def test_network_error_returns_none(self):
        provider = lookup.OpenFoodFactsProvider()

        with patch.object(requests, 'get', side_effect=requests.RequestException('timeout')):
            self.assertIsNone(provider._get('https://example.com'))

    def test_non_200_returns_none(self):
        provider = lookup.OpenFoodFactsProvider()

        with patch.object(requests, 'get', return_value=response(status_code=503)):
            self.assertIsNone(provider._get('https://example.com'))

    def test_ok_response_is_passed_through(self):
        provider = lookup.OpenFoodFactsProvider()
        ok = response(json_data={'status': 1})

        with patch.object(requests, 'get', return_value=ok):
            self.assertIs(provider._get('https://example.com'), ok)


class OgImageTests(SimpleTestCase):
    def test_placeholders_and_vectors_are_rejected(self):
        cases = {
            '<meta property="og:image" content="https://site/photo.jpg">': 'https://site/photo.jpg',
            '<meta name="twitter:image" content="https://site/p.png">': 'https://site/p.png',
            '<meta property="og:image" content="https://site/nofoto.svg">': '',
            '<meta property="og:image" content="https://site/no-image.png">': '',
            '<meta property="og:image" content="/relative.jpg">': '',
            '<meta property="og:image" content="https://site/icon.svg">': '',
            '<html></html>': '',
        }
        for page, expected in cases.items():
            with self.subTest(page=page):
                self.assertEqual(lookup._og_image(page), expected)


class LookupExternalTests(SimpleTestCase):
    def _providers(self, *results):
        providers = []
        for index, info in enumerate(results):
            provider = Mock()
            provider.name = f'provider-{index}'
            provider.enabled = True
            if isinstance(info, Exception):
                provider.lookup.side_effect = info
            else:
                provider.lookup.return_value = info
            providers.append(provider)
        return providers

    def test_name_comes_from_first_hit_and_photo_is_backfilled(self):
        first = lookup.BarcodeInfo(barcode=BARCODE, name='Название', source='a')
        second = lookup.BarcodeInfo(
            barcode=BARCODE, name='Другое', image_url='https://img/x.jpg', source='b',
        )

        with patch.object(lookup, 'PROVIDERS', self._providers(first, second)):
            result = lookup.lookup_external(BARCODE)

        self.assertEqual(result.name, 'Название')
        self.assertEqual(result.image_url, 'https://img/x.jpg')

    def test_search_stops_once_name_and_photo_are_known(self):
        complete = lookup.BarcodeInfo(
            barcode=BARCODE, name='Готово', image_url='https://img/y.jpg', source='a',
        )
        providers = self._providers(complete, complete)

        with patch.object(lookup, 'PROVIDERS', providers):
            lookup.lookup_external(BARCODE)

        providers[1].lookup.assert_not_called()

    def test_broken_provider_never_breaks_the_flow(self):
        good = lookup.BarcodeInfo(barcode=BARCODE, name='Живой', source='b')

        with patch.object(lookup, 'PROVIDERS', self._providers(RuntimeError('сайт лёг'), good)):
            result = lookup.lookup_external(BARCODE)

        self.assertEqual(result.name, 'Живой')

    def test_disabled_provider_is_skipped(self):
        providers = self._providers(None)
        providers[0].enabled = False

        with patch.object(lookup, 'PROVIDERS', providers):
            self.assertIsNone(lookup.lookup_external(BARCODE))

        providers[0].lookup.assert_not_called()

    def test_all_misses_return_none(self):
        with patch.object(lookup, 'PROVIDERS', self._providers(None, None)):
            self.assertIsNone(lookup.lookup_external(BARCODE))


class LookupWithCacheTests(TestCase):
    def test_blank_barcode_short_circuits(self):
        self.assertEqual(lookup.lookup_with_cache('  '), (None, False))

    def test_cached_answer_never_hits_the_network(self):
        BarcodeCache.objects.create(
            barcode=BARCODE, name='Из кеша', brand='Бренд',
            category_hint='Категория', image_url='https://img/c.jpg', source='openfoodfacts.org',
        )

        with patch.object(lookup, 'lookup_external') as external:
            info, cached = lookup.lookup_with_cache(BARCODE)

        external.assert_not_called()
        self.assertTrue(cached)
        self.assertEqual(info.name, 'Из кеша')
        self.assertEqual(info.category, 'Категория')

    def test_external_hit_is_cached_for_next_scan(self):
        found = lookup.BarcodeInfo(
            barcode=BARCODE, name='Свежий', brand='Б', category='К',
            image_url='https://img/n.jpg', source='upcitemdb.com',
        )

        with patch.object(lookup, 'lookup_external', return_value=found):
            info, cached = lookup.lookup_with_cache(BARCODE)

        self.assertFalse(cached)
        self.assertEqual(info.name, 'Свежий')
        entry = BarcodeCache.objects.get(barcode=BARCODE)
        self.assertEqual(entry.name, 'Свежий')
        self.assertEqual(entry.source, 'upcitemdb.com')

    def test_external_miss_is_not_cached(self):
        with patch.object(lookup, 'lookup_external', return_value=None):
            self.assertEqual(lookup.lookup_with_cache(BARCODE), (None, False))

        self.assertFalse(BarcodeCache.objects.filter(barcode=BARCODE).exists())

    @override_settings(BARCODE_LOOKUP_ENABLED=False)
    def test_disabled_lookup_does_not_call_providers(self):
        with patch.object(lookup, 'lookup_external') as external:
            self.assertEqual(lookup.lookup_with_cache(BARCODE), (None, False))

        external.assert_not_called()

    def test_info_serializes_to_dict(self):
        info = lookup.BarcodeInfo(barcode=BARCODE, name='Товар', source='ean13.info')

        self.assertEqual(info.as_dict(), {
            'barcode': BARCODE, 'name': 'Товар', 'brand': '',
            'category': '', 'image_url': '', 'source': 'ean13.info',
        })
