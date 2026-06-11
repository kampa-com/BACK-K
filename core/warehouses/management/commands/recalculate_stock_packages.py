from datetime import datetime, time

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date

from warehouses.models import Stock, StockMovement


REFERENCE_TYPE = 'stock_package_recalculation'


class Command(BaseCommand):
    help = (
        'Treat current stock quantities as package counts and convert them to '
        'base product units. Dry-run by default.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--since',
            default='2026-06-08',
            help='Product.updated_at lower bound (YYYY-MM-DD).',
        )
        parser.add_argument(
            '--company-id',
            type=int,
            help='Limit stock rows to one company.',
        )
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Apply recalculation. Without this flag only a preview is printed.',
        )

    def handle(self, *args, **options):
        since = parse_date(options['since'])
        if since is None:
            raise CommandError('--since must use YYYY-MM-DD format.')

        since_at = timezone.make_aware(datetime.combine(since, time.min))
        queryset = (
            Stock.objects.filter(product__updated_at__gte=since_at)
            .select_related('product', 'warehouse')
            .prefetch_related('product__packages')
            .order_by('warehouse_id', 'product_id')
        )
        if options['company_id']:
            queryset = queryset.filter(warehouse__company_id=options['company_id'])

        candidates = []
        skipped = []
        for stock in queryset:
            if StockMovement.objects.filter(
                reference_type=REFERENCE_TYPE,
                reference_id=stock.id,
            ).exists():
                skipped.append((stock, 'stock was already recalculated'))
                continue

            packages = [
                package
                for package in stock.product.packages.all()
                if package.is_active and package.units_count > 1
            ]
            if len(packages) != 1:
                skipped.append(
                    (stock, f'expected one active package, found {len(packages)}')
                )
                continue

            package = packages[0]
            new_quantity = stock.quantity * package.units_count
            new_reserved = stock.reserved * package.units_count
            candidates.append(
                {
                    'stock': stock,
                    'package': package,
                    'new_quantity': new_quantity,
                    'new_reserved': new_reserved,
                    'delta': new_quantity - stock.quantity,
                }
            )

        mode = 'APPLY' if options['apply'] else 'DRY RUN'
        self.stdout.write(
            f'{mode}: since={since.isoformat()}, candidates={len(candidates)}, '
            f'skipped={len(skipped)}'
        )
        for correction in candidates:
            stock = correction['stock']
            package = correction['package']
            self.stdout.write(
                f'  stock={stock.id} product={stock.product_id} '
                f'"{stock.product.name}" warehouse={stock.warehouse_id}: '
                f'{stock.quantity} package(s) x {package.units_count} '
                f'= {correction["new_quantity"]} {stock.product.unit}'
            )
        for stock, reason in skipped:
            self.stdout.write(
                self.style.WARNING(
                    f'  SKIP stock={stock.id} product={stock.product_id} '
                    f'"{stock.product.name}": {reason}'
                )
            )

        if not options['apply']:
            self.stdout.write(
                self.style.WARNING(
                    'No data changed. Run again with --apply after reviewing the preview.'
                )
            )
            return

        applied_count = 0
        with transaction.atomic():
            for correction in candidates:
                stock = Stock.objects.select_for_update().get(
                    pk=correction['stock'].pk
                )
                if StockMovement.objects.filter(
                    reference_type=REFERENCE_TYPE,
                    reference_id=stock.id,
                ).exists():
                    continue

                old_quantity = stock.quantity
                old_reserved = stock.reserved
                stock.quantity = correction['new_quantity']
                stock.reserved = correction['new_reserved']
                stock.save(update_fields=['quantity', 'reserved', 'updated_at'])

                StockMovement.objects.create(
                    product=stock.product,
                    warehouse=stock.warehouse,
                    movement_type='adjustment',
                    quantity=abs(correction['delta']),
                    reference_type=REFERENCE_TYPE,
                    reference_id=stock.id,
                    note=(
                        f'Stock package recalculation: quantity {old_quantity} -> '
                        f'{stock.quantity}, reserved {old_reserved} -> {stock.reserved}, '
                        f'package factor {correction["package"].units_count}'
                    ),
                )
                applied_count += 1

        self.stdout.write(
            self.style.SUCCESS(f'Recalculated {applied_count} stock row(s).')
        )
