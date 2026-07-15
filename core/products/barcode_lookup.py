"""External barcode databases lookup.

When a scanned barcode is not in the catalog, we ask public barcode databases for
the product name so the operator only has to enter the quantity (and prices for a
brand new product) instead of typing the whole product card by hand.

Providers are queried in order, first hit wins:
  1. EAN-Search.org  — official REST API, requires a token (``EAN_SEARCH_TOKEN``).
  2. ean13.info      — no public API, the product page HTML is parsed.
  3. barcode-list.ru — no public API, the search page HTML is parsed.

Providers 2 and 3 are best-effort: if the site is down, changed its markup or does
not know the barcode, the provider returns ``None`` and the operator simply types
the name manually. An external site must never break the receiving flow, so every
network/parsing error is swallowed and logged.

Successful answers are cached in :class:`products.models.BarcodeCache`, so scanning
the same barcode twice never hits the network again.
"""
import html
import logging
import re
from dataclasses import dataclass

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

TIMEOUT = 6  # seconds per external request — receiving must not hang on a slow site
USER_AGENT = 'Mozilla/5.0 (compatible; KampaCRM/1.0)'


@dataclass
class BarcodeInfo:
    """What an external database knows about a barcode."""

    barcode: str
    name: str
    brand: str = ''
    category: str = ''
    source: str = ''

    def as_dict(self):
        return {
            'barcode': self.barcode,
            'name': self.name,
            'brand': self.brand,
            'category': self.category,
            'source': self.source,
        }


def _text(raw):
    """Strip tags and collapse whitespace in a chunk of HTML."""
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', raw))).strip()


class BaseProvider:
    name = ''
    enabled = True

    def lookup(self, barcode):
        raise NotImplementedError

    def _get(self, url, **kwargs):
        try:
            response = requests.get(
                url,
                timeout=TIMEOUT,
                headers={'User-Agent': USER_AGENT, 'Accept-Language': 'ru,uk,en'},
                **kwargs,
            )
        except requests.RequestException as error:
            logger.warning('%s: network error (%s)', self.name, error)
            return None
        if response.status_code != 200:
            logger.info('%s: HTTP %s for %s', self.name, response.status_code, url)
            return None
        return response


class EanSearchProvider(BaseProvider):
    """Official API: https://www.ean-search.org/ean-database-api.html (token required)."""

    name = 'ean-search.org'
    URL = 'https://api.ean-search.org/api'

    @property
    def enabled(self):
        return bool(getattr(settings, 'EAN_SEARCH_TOKEN', ''))

    def lookup(self, barcode):
        response = self._get(
            self.URL,
            params={
                'token': settings.EAN_SEARCH_TOKEN,
                'op': 'barcode-lookup',
                'format': 'json',
                'ean': barcode,
                'language': 'ru',
            },
        )
        if response is None:
            return None

        try:
            payload = response.json()
        except ValueError:
            logger.warning('%s: invalid JSON', self.name)
            return None

        if not isinstance(payload, list) or not payload:
            return None

        item = payload[0]
        if 'error' in item or not item.get('name'):
            return None

        return BarcodeInfo(
            barcode=barcode,
            name=item['name'].strip()[:255],
            category=(item.get('categoryName') or '').strip()[:120],
            source=self.name,
        )


class Ean13InfoProvider(BaseProvider):
    """ean13.info — no API.

    ``/search?q=<code>`` redirects to the product page ``/<code>.htm``; the name is
    in ``<h1>``, the manufacturer and category are in the meta description.
    """

    name = 'ean13.info'
    URL = 'https://ean13.info/search'

    H1_RE = re.compile(r'<h1[^>]*>(?P<name>.*?)</h1>', re.IGNORECASE | re.DOTALL)
    DESCRIPTION_RE = re.compile(
        r'<meta\s+name="description"\s+content="(?P<text>[^"]*)"', re.IGNORECASE
    )
    BRAND_RE = re.compile(r'Виробник\s+(?P<brand>[^.…]+)')
    CATEGORY_RE = re.compile(r'Категорія\s+(?P<category>[^.…]+)')
    # For an unknown code the site serves a stub page: "Код 123… поки що відсутній у базі"
    NOT_FOUND_RE = re.compile(r'відсутн|отсутств|not found', re.IGNORECASE)

    def lookup(self, barcode):
        response = self._get(self.URL, params={'q': barcode})
        if response is None:
            return None

        # A miss does not redirect to the /<code>.htm product page.
        if barcode not in response.url:
            return None

        match = self.H1_RE.search(response.text)
        if not match:
            return None

        name = _text(match.group('name'))
        if not name or barcode in name or self.NOT_FOUND_RE.search(name):
            return None

        brand = ''
        category = ''
        description = self.DESCRIPTION_RE.search(response.text)
        if description:
            text = html.unescape(description.group('text'))
            brand_match = self.BRAND_RE.search(text)
            category_match = self.CATEGORY_RE.search(text)
            if brand_match:
                brand = brand_match.group('brand').strip()[:120]
            if category_match:
                category = category_match.group('category').strip()[:120]

        return BarcodeInfo(
            barcode=barcode,
            name=name[:255],
            brand=brand,
            category=category,
            source=self.name,
        )


class BarcodeListProvider(BaseProvider):
    """barcode-list.ru — no API.

    The search page title reads "<Name> - Штрих-код: <code>"; a miss renders
    "Поиск:<code>" instead.
    """

    name = 'barcode-list.ru'
    URL = 'https://barcode-list.ru/barcode/RU/Поиск.htm'

    H1_RE = re.compile(
        r'<h1[^>]*class="pageTitle"[^>]*>(?P<title>.*?)</h', re.IGNORECASE | re.DOTALL
    )
    ROW_RE = re.compile(r'<tr[^>]*>(?P<row>.*?)</tr>', re.IGNORECASE | re.DOTALL)
    CELL_RE = re.compile(r'<td[^>]*>(?P<cell>.*?)</td>', re.IGNORECASE | re.DOTALL)

    def lookup(self, barcode):
        response = self._get(self.URL, params={'barcode': barcode})
        if response is None:
            return None

        name = self._name_from_title(response.text, barcode) or self._name_from_table(
            response.text, barcode
        )
        if not name:
            return None

        return BarcodeInfo(barcode=barcode, name=name[:255], source=self.name)

    def _name_from_title(self, page, barcode):
        match = self.H1_RE.search(page)
        if not match:
            return ''

        title = _text(match.group('title'))
        if title.lower().startswith('поиск'):  # "Поиск:4600494001352" — not found
            return ''

        name = title.split(' - Штрих-код')[0].strip()
        return '' if name == barcode else name

    def _name_from_table(self, page, barcode):
        """Fallback: first row of the results table (the most voted name)."""
        for row in self.ROW_RE.finditer(page):
            cells = [_text(cell) for cell in self.CELL_RE.findall(row.group('row'))]
            # [#, barcode, name, unit, votes]
            if len(cells) >= 3 and cells[1] == barcode and cells[2]:
                return cells[2]
        return ''


PROVIDERS = [
    EanSearchProvider(),
    Ean13InfoProvider(),
    BarcodeListProvider(),
]


def lookup_external(barcode):
    """Query external databases in order. Never raises: an outage returns ``None``."""
    for provider in PROVIDERS:
        if not provider.enabled:
            continue
        try:
            info = provider.lookup(barcode)
        except Exception as error:  # noqa: BLE001 — an external site must not break the flow
            logger.warning('Barcode provider %s failed: %s', provider.name, error)
            continue
        if info is not None:
            logger.info('Barcode %s resolved by %s: %s', barcode, provider.name, info.name)
            return info

    logger.info('Barcode %s not found in any external database', barcode)
    return None


def lookup_with_cache(barcode):
    """Resolve a barcode through the local cache, then the external databases.

    Returns ``(BarcodeInfo | None, cached: bool)``. Results are cached so the same
    scan never hits the network twice and keeps working offline.
    """
    from .models import BarcodeCache

    barcode = (barcode or '').strip()
    if not barcode:
        return None, False

    cached = BarcodeCache.objects.filter(barcode=barcode).first()
    if cached is not None:
        return (
            BarcodeInfo(
                barcode=cached.barcode,
                name=cached.name,
                brand=cached.brand,
                category=cached.category_hint,
                source=cached.source,
            ),
            True,
        )

    if not getattr(settings, 'BARCODE_LOOKUP_ENABLED', True):
        return None, False

    info = lookup_external(barcode)
    if info is None:
        return None, False

    BarcodeCache.objects.update_or_create(
        barcode=info.barcode,
        defaults={
            'name': info.name,
            'brand': info.brand,
            'category_hint': info.category,
            'source': info.source,
        },
    )
    return info, False
