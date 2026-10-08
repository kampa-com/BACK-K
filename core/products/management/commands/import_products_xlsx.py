from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from companies.models import Company
from products.importers import ImportFileError, import_products, read_rows
from warehouses.models import Warehouse


class Command(BaseCommand):
    help = (
        'Загрузить товары из Excel-выгрузки (колонки: Название товара, Штрихкод, Закуп. цена, '
        'Прод. цена, Ед. изм, Категория). Сначала запустите с --dry-run: он покажет результат '
        'и ничего не запишет.'
    )

    def add_arguments(self, parser):
        parser.add_argument('path', help='Путь к .xlsx файлу')
        parser.add_argument('--company-id', type=int, help='ID компании (если в базе одна — можно не указывать)')
        parser.add_argument('--warehouse-id', type=int, help='ID склада (если у компании один — можно не указывать)')
        parser.add_argument('--user-email', help='Кто будет записан создателем товаров')
        parser.add_argument('--dry-run', action='store_true', help='Показать, что произойдёт, и ничего не записывать')
        parser.add_argument('--update-existing', action='store_true',
                            help='У товаров с уже существующим штрихкодом обновить цены (по умолчанию они пропускаются)')
        parser.add_argument('--include-placeholders', action='store_true',
                            help='Загружать и пустые заготовки «Новый продукт» с нулевой ценой')

    def handle(self, *args, **options):
        company = self._pick_company(options['company_id'])
        warehouse = self._pick_warehouse(company, options['warehouse_id'])
        created_by = None
        if options['user_email']:
            created_by = User.objects.filter(email=options['user_email']).first()
            if created_by is None:
                raise CommandError(f'Пользователь {options["user_email"]} не найден.')

        try:
            rows, read_errors = read_rows(options['path'])
            report = import_products(
                rows, company=company, warehouse=warehouse, created_by=created_by,
                update_existing=options['update_existing'],
                include_placeholders=options['include_placeholders'],
                dry_run=options['dry_run'], read_errors=read_errors,
            )
        except ImportFileError as exc:
            raise CommandError(str(exc))

        self._print(report, company, warehouse, len(rows))

    def _pick_company(self, company_id):
        companies = Company.objects.all()
        if company_id:
            company = companies.filter(pk=company_id).first()
            if company is None:
                raise CommandError(f'Компания {company_id} не найдена.')
            return company
        if companies.count() != 1:
            listing = ', '.join(f'{c.pk}: {c.name}' for c in companies[:10]) or 'компаний нет — создайте её в системе'
            raise CommandError(f'Укажите --company-id. Доступно: {listing}.')
        return companies.get()

    def _pick_warehouse(self, company, warehouse_id):
        warehouses = Warehouse.objects.filter(company=company)
        if warehouse_id:
            warehouse = warehouses.filter(pk=warehouse_id).first()
            if warehouse is None:
                raise CommandError(f'Склад {warehouse_id} не найден в компании «{company.name}».')
            return warehouse
        if warehouses.count() != 1:
            listing = ', '.join(f'{w.pk}: {w.name}' for w in warehouses[:10]) or 'складов нет — создайте склад в системе'
            raise CommandError(f'Укажите --warehouse-id. Доступно: {listing}.')
        return warehouses.get()

    def _print(self, report, company, warehouse, total_rows):
        out = self.stdout.write
        mode = 'ПРОВЕРКА (ничего не записано)' if report.dry_run else 'ЗАГРУЖЕНО'
        out(self.style.MIGRATE_HEADING(f'{mode}: компания «{company.name}», склад «{warehouse.name}»'))
        out(f'Строк с данными в файле: {total_rows}')
        out(f'  создано товаров:           {report.created}')
        out(f'  из них с остатком:         {report.products_with_stock} (итого штук: {report.stock_total})')
        if report.negative_stock:
            out(self.style.WARNING(f'  из них с остатком в минусе: {report.negative_stock} — пополните склад закупкой'))
        out(f'  обновлено цен:             {report.updated}')
        out(f'  уже были (по штрихкоду):   {report.skipped_existing}')
        out(f'  пропущено заготовок:       {len(report.skipped_placeholders)}')
        out(f'  создано категорий:         {len(report.categories_created)}'
            + (f' ({", ".join(sorted(set(report.categories_created)))})' if report.categories_created else ''))
        if report.renamed_duplicates:
            out(self.style.WARNING(f'Повторяющиеся названия ({len(report.renamed_duplicates)}) — к ним добавлен хвост штрихкода:'))
            for line, old, new in report.renamed_duplicates[:20]:
                out(f'  строка {line}: «{old}» → «{new}»')
        if report.zero_price:
            out(self.style.WARNING(f'Цена продажи 0 у {len(report.zero_price)} товаров — проставьте цены:'))
            for line, name in report.zero_price[:20]:
                out(f'  строка {line}: {name}')
        if report.errors:
            out(self.style.ERROR(f'Ошибки в строках ({len(report.errors)}), эти строки не загружены:'))
            for line, reason in report.errors[:30]:
                out(f'  строка {line}: {reason}')
        if report.dry_run:
            out('Если всё верно — запустите ту же команду без --dry-run.')
