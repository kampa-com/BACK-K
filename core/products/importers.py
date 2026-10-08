"""Импорт каталога товаров из Excel-выгрузки (формат UMAG: «Название товара», «Штрихкод», ...)."""
from dataclasses import dataclass, field
from io import BytesIO
from decimal import Decimal, InvalidOperation

from django.db import transaction

from warehouses.models import Stock, StockMovement

from .models import Category, Product

#: Заголовок колонки → поле. Сравнение без регистра и лишних пробелов.
COLUMN_ALIASES = {
    'название товара': 'name',
    'название': 'name',
    'наименование': 'name',
    'штрихкод': 'barcode',
    'штрих-код': 'barcode',
    'артикул': 'sku',
    'закуп. цена': 'purchase_price',
    'закупочная цена': 'purchase_price',
    'цена закупки': 'purchase_price',
    'прод. цена': 'selling_price',
    'продажная цена': 'selling_price',
    'цена продажи': 'selling_price',
    # Количество на складе: выгрузка остатков UMAG («Кол-во») и наш экспорт («Остаток»).
    'кол-во': 'quantity',
    'количество': 'quantity',
    'остаток': 'quantity',
    'оптовая цена': 'wholesale_price',
    'ед. изм': 'unit',
    'ед. изм.': 'unit',
    'категория': 'category',
}

UNIT_ALIASES = {
    'шт': 'pcs', 'шт.': 'pcs', 'кг': 'kg', 'л': 'l', 'м': 'm', 'м2': 'm2', 'м²': 'm2', 'м3': 'm3', 'м³': 'm3',
}

#: Категория, которую выгрузка ставит «по умолчанию», — это отсутствие категории.
UNSET_CATEGORIES = {'незаданные', 'без категории', ''}

PLACEHOLDER_NAMES = {'новый продукт'}

MAX_MONEY = Decimal('9999999999.99')


@dataclass
class ImportRow:
    line: int
    name: str
    barcode: str = ''
    sku: str = ''
    purchase_price: Decimal = Decimal('0')
    selling_price: Decimal = Decimal('0')
    unit: str = 'pcs'
    category: str = ''
    quantity: Decimal = Decimal('0')


@dataclass
class ImportReport:
    created: int = 0
    updated: int = 0
    skipped_existing: int = 0
    skipped_placeholders: list = field(default_factory=list)
    renamed_duplicates: list = field(default_factory=list)   # (строка, было, стало)
    zero_price: list = field(default_factory=list)           # (строка, название)
    errors: list = field(default_factory=list)               # (строка, причина)
    categories_created: list = field(default_factory=list)
    products_with_stock: int = 0
    negative_stock: int = 0
    stock_total: Decimal = Decimal('0')
    dry_run: bool = False


class ImportFileError(ValueError):
    """Файл нельзя разобрать целиком (нет нужных колонок, не Excel)."""


def _clean_text(value):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return ' '.join(str(value).split())


def _money(value, line, column, errors, allow_negative=False):
    if value is None or value == '':
        return Decimal('0')
    try:
        number = Decimal(str(value).replace(' ', '').replace(',', '.'))
    except InvalidOperation:
        errors.append((line, f'«{column}»: «{value}» — не число'))
        return None
    if not number.is_finite() or (number < 0 and not allow_negative) or abs(number) > MAX_MONEY:
        errors.append((line, f'«{column}»: недопустимое значение {value}'))
        return None
    return number.quantize(Decimal('0.01'))


def read_rows(path):
    """Прочитать xlsx в список ImportRow + ошибки строк. Пустые строки пропускаются."""
    import zipfile

    import openpyxl
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except (InvalidFileException, zipfile.BadZipFile, OSError, KeyError, ValueError) as exc:
        raise ImportFileError(f'Не удалось открыть файл как Excel (.xlsx): {exc}') from exc

    # Режим read_only держит файл открытым, пока книгу не закроют.
    try:
        raw_rows = list(workbook.worksheets[0].iter_rows(values_only=True))
    finally:
        workbook.close()

    if not raw_rows:
        raise ImportFileError('Файл пустой.')
    header, body = raw_rows[0], raw_rows[1:]

    columns = {}
    for index, title in enumerate(header):
        field_name = COLUMN_ALIASES.get(_clean_text(title).lower())
        if field_name and field_name not in columns.values():
            columns[index] = field_name
    if 'name' not in columns.values() or 'selling_price' not in columns.values():
        raise ImportFileError(
            'В файле нет обязательных колонок «Название товара» и «Прод. цена». '
            f'Найдены: {", ".join(_clean_text(t) for t in header if t) or "—"}.'
        )

    rows, errors = [], []
    for line, raw in enumerate(body, start=2):
        record = {columns[i]: raw[i] for i in columns if i < len(raw)}
        name = _clean_text(record.get('name'))
        if not name and not _clean_text(record.get('barcode')):
            continue
        if not name:
            errors.append((line, 'нет названия товара'))
            continue
        if len(name) > 255:
            errors.append((line, f'название длиннее 255 символов: «{name[:40]}…»'))
            continue

        purchase = _money(record.get('purchase_price'), line, 'Закуп. цена', errors)
        selling = _money(record.get('selling_price'), line, 'Прод. цена', errors)
        # Отрицательный остаток бывает в учёте (продали больше, чем оприходовали) —
        # в выгрузке UMAG так и есть, поэтому количество, в отличие от цен, может быть < 0.
        quantity = _money(record.get('quantity'), line, 'Кол-во', errors, allow_negative=True)
        if purchase is None or selling is None or quantity is None:
            continue

        unit_raw = _clean_text(record.get('unit')).lower()
        unit = UNIT_ALIASES.get(unit_raw, 'pcs')
        barcode = _clean_text(record.get('barcode'))
        if len(barcode) > 100:
            errors.append((line, 'штрихкод длиннее 100 символов'))
            continue

        rows.append(ImportRow(
            line=line, name=name, barcode=barcode, sku=_clean_text(record.get('sku'))[:100],
            purchase_price=purchase, selling_price=selling, unit=unit,
            category=_clean_text(record.get('category')), quantity=quantity,
        ))
    return rows, errors


def _unique_name(name, barcode, taken):
    """Название, свободное в пределах компании: к дублю добавляется хвост штрихкода."""
    tail = barcode[-4:] if barcode else ''
    candidate = f'{name} ({tail})' if tail else f'{name} (2)'
    n = 2
    while candidate.lower() in taken:
        n += 1
        candidate = f'{name} ({tail or n}-{n})'
    return candidate


def import_products(rows, *, company, warehouse, created_by=None, update_existing=False,
                    include_placeholders=False, dry_run=False, read_errors=None):
    """Загрузить товары в компанию. Всё в одной транзакции: либо всё, либо ничего.

    * Пустые заготовки «Новый продукт» с нулевой ценой пропускаются (если не включено обратное).
    * Товар с уже существующим штрихкодом не дублируется: пропускается или, при
      ``update_existing``, получает новые цены.
    * Совпавшее название при другом штрихкоде получает суффикс — название уникально в компании.
    * Остаток у новых товаров нулевой (в выгрузке его нет); строка остатка на складе заводится.
    """
    report = ImportReport(dry_run=dry_run, errors=list(read_errors or []))

    if warehouse.company_id != company.id:
        raise ImportFileError('Склад принадлежит другой компании.')

    existing_by_barcode = {
        p.barcode: p for p in Product.objects.filter(company=company).exclude(barcode='')
    }
    taken_names = {n.lower() for n in Product.objects.filter(company=company).values_list('name', flat=True)}
    categories = {c.name.lower(): c for c in Category.objects.filter(company=company)}
    seen_barcodes = set()

    with transaction.atomic():
        for row in rows:
            is_placeholder = (
                row.name.lower() in PLACEHOLDER_NAMES and row.selling_price == 0 and row.quantity == 0
            )
            if is_placeholder and not include_placeholders:
                report.skipped_placeholders.append(row.line)
                continue

            if row.barcode:
                if row.barcode in seen_barcodes:
                    report.errors.append((row.line, f'штрихкод {row.barcode} повторяется в файле'))
                    continue
                seen_barcodes.add(row.barcode)

                existing = existing_by_barcode.get(row.barcode)
                if existing is not None:
                    if update_existing:
                        existing.purchase_price = row.purchase_price
                        existing.selling_price = row.selling_price
                        existing.save(update_fields=['purchase_price', 'selling_price', 'updated_at'])
                        report.updated += 1
                    else:
                        report.skipped_existing += 1
                    continue

            name = row.name
            if name.lower() in taken_names:
                new_name = _unique_name(name, row.barcode, taken_names)
                report.renamed_duplicates.append((row.line, name, new_name))
                name = new_name
            taken_names.add(name.lower())

            category = None
            if row.category.lower() not in UNSET_CATEGORIES:
                category = categories.get(row.category.lower())
                if category is None:
                    category = Category.objects.create(name=row.category, company=company)
                    categories[row.category.lower()] = category
                    report.categories_created.append(row.category)

            if row.selling_price == 0:
                report.zero_price.append((row.line, name))

            product = Product.objects.create(
                name=name, sku=row.sku, barcode=row.barcode, category=category,
                company=company, warehouse=warehouse, unit=row.unit,
                purchase_price=row.purchase_price, selling_price=row.selling_price,
                vip_price=row.selling_price, regional_price=row.selling_price,
                created_by=created_by,
            )
            stock, _ = Stock.objects.get_or_create(product=product, warehouse=warehouse)
            if row.quantity != 0:
                # Остаток записываем движением, а не «из воздуха»: в истории видно, откуда он взялся.
                old_quantity = stock.quantity
                stock.quantity += row.quantity
                stock.save(update_fields=['quantity', 'updated_at'])
                if row.quantity > 0:
                    movement_type, note = 'in', 'Начальный остаток при импорте из файла.'
                else:
                    # В движениях хранится модуль изменения, а знак восстанавливает история по
                    # примечанию «Было … Стало …» — так же пишет ручная корректировка остатка.
                    movement_type = 'adjustment'
                    note = (
                        'Начальный остаток при импорте из файла (отрицательный). '
                        f'Было: qty={old_quantity}, reserved={stock.reserved}. '
                        f'Стало: qty={stock.quantity}, reserved={stock.reserved}.'
                    )
                    report.negative_stock += 1
                StockMovement.objects.create(
                    product=product, warehouse=warehouse, movement_type=movement_type,
                    quantity=abs(row.quantity), reference_type='initial_stock', reference_id=stock.id,
                    note=note, created_by=created_by,
                )
                report.products_with_stock += 1
                report.stock_total += row.quantity
            report.created += 1

        # Проверка без записи: выполняем всё по-настоящему (так видны и ошибки БД),
        # а в конце откатываем транзакцию.
        if dry_run:
            transaction.set_rollback(True)
    return report


# ---------------------------------------------------------------- экспорт / шаблон

#: Колонки экспорта совпадают с форматом импорта (и с выгрузкой UMAG), поэтому файл
#: из «Экспорта» можно отредактировать и загрузить обратно.
EXPORT_COLUMNS = [
    'Название товара', 'Штрихкод', 'Артикул', 'Закуп. цена', 'Прод. цена', 'Ед. изм', 'Категория', 'Остаток',
]
UNIT_TITLES = {'pcs': 'шт', 'kg': 'кг', 'l': 'л', 'm': 'м', 'm2': 'м²', 'm3': 'м³'}


FORMULA_PREFIXES = ('=', '+', '-', '@', chr(9), chr(13))


def _safe_cell(value):
    """Защита от формул: ячейка, начинающаяся с = + - @, в Excel исполняется как формула."""
    if isinstance(value, str) and value[:1] in FORMULA_PREFIXES:
        return "'" + value
    return value


def _workbook_bytes(rows):
    import openpyxl

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = 'data'
    sheet.append(EXPORT_COLUMNS)
    for row in rows:
        sheet.append([_safe_cell(value) for value in row])
    for column, width in zip('ABCDEFGH', (40, 18, 16, 12, 12, 8, 18, 10)):
        sheet.column_dimensions[column].width = width
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def export_products_xlsx(products):
    """Каталог в xlsx. ``products`` — queryset уже суженный до компании вызывающим."""
    from django.db.models import Sum

    rows = []
    for product in products.select_related('category').annotate(stock_total=Sum('stocks__quantity')):
        rows.append([
            product.name, product.barcode, product.sku, float(product.purchase_price),
            float(product.selling_price), UNIT_TITLES.get(product.unit, 'шт'),
            product.category.name if product.category else '', float(product.stock_total or 0),
        ])
    return _workbook_bytes(rows)


def template_xlsx():
    """Пустой шаблон с одной примерной строкой."""
    return _workbook_bytes([['Футболка Basic', '2110000000001', 'TSH-01', 600, 1200, 'шт', 'Футболки', 0]])


def report_to_dict(report):
    """Отчёт импорта в виде, пригодном для JSON-ответа."""
    return {
        'dry_run': report.dry_run,
        'created': report.created,
        'products_with_stock': report.products_with_stock,
        'negative_stock': report.negative_stock,
        'stock_total': str(report.stock_total),
        'updated': report.updated,
        'skipped_existing': report.skipped_existing,
        'skipped_placeholders': len(report.skipped_placeholders),
        'categories_created': sorted(set(report.categories_created)),
        'renamed_duplicates': [
            {'line': line, 'old': old, 'new': new} for line, old, new in report.renamed_duplicates
        ],
        'zero_price': [{'line': line, 'name': name} for line, name in report.zero_price],
        'errors': [{'line': line, 'reason': reason} for line, reason in report.errors],
    }
