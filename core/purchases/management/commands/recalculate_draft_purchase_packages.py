from datetime import datetime, time

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date

from purchases.models import PurchaseItem, PurchaseItemPackage


class Command(BaseCommand):
    help = (
        'Convert package counts in draft purchases to base product units. '
        'Dry-run by default.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--since',
            default='2026-06-08',
            help='Purchase.updated_at lower bound (YYYY-MM-DD).',
        )
        parser.add_argument(
            '--company-id',
            type=int,
            help='Limit purchase items to one company.',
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
            PurchaseItem.objects.filter(
                purchase__status='draft',
                purchase__updated_at__gte=since_at,
            )
            .select_related('purchase', 'product', 'package_selection')
            .prefetch_related('product__packages')
            .order_by('purchase_id', 'id')
        )
        if options['company_id']:
            queryset = queryset.filter(purchase__company_id=options['company_id'])

        candidates = []
        skipped = []
        for item in queryset:
            if hasattr(item, 'package_selection'):
                skipped.append((item, 'package is already assigned'))
                continue

            packages = [
                package
                for package in item.product.packages.all()
                if package.is_active and package.units_count > 1
            ]
            if len(packages) != 1:
                skipped.append(
                    (item, f'expected one active package, found {len(packages)}')
                )
                continue

            package = packages[0]
            candidates.append(
                {
                    'item': item,
                    'package': package,
                    'package_quantity': item.quantity,
                    'quantity': item.quantity * package.units_count,
                    'price': item.price / package.units_count,
                }
            )

        mode = 'APPLY' if options['apply'] else 'DRY RUN'
        self.stdout.write(
            f'{mode}: since={since.isoformat()}, candidates={len(candidates)}, '
            f'skipped={len(skipped)}'
        )
        for correction in candidates:
            item = correction['item']
            package = correction['package']
            self.stdout.write(
                f'  purchase={item.purchase.number} item={item.id} '
                f'product={item.product_id} "{item.product.name}": '
                f'{item.quantity} package(s) x {package.units_count} '
                f'= {correction["quantity"]} {item.product.unit}; '
                f'price {item.price} -> {correction["price"]}'
            )
        for item, reason in skipped:
            self.stdout.write(
                self.style.WARNING(
                    f'  SKIP purchase={item.purchase.number} item={item.id} '
                    f'product={item.product_id} "{item.product.name}": {reason}'
                )
            )

        if not options['apply']:
            self.stdout.write(
                self.style.WARNING(
                    'No data changed. Run again with --apply after reviewing the preview.'
                )
            )
            return

        purchase_ids = set()
        with transaction.atomic():
            for correction in candidates:
                item = PurchaseItem.objects.select_for_update().get(
                    pk=correction['item'].pk
                )
                if item.purchase.status != 'draft':
                    raise CommandError(
                        f'Purchase {item.purchase.number} is no longer draft. '
                        'Nothing was changed.'
                    )
                if PurchaseItemPackage.objects.filter(purchase_item=item).exists():
                    continue

                item.quantity = correction['quantity']
                item.price = correction['price']
                item.save(update_fields=['quantity', 'price'])
                PurchaseItemPackage.objects.create(
                    purchase_item=item,
                    package=correction['package'],
                    package_quantity=correction['package_quantity'],
                )
                purchase_ids.add(item.purchase_id)

            from purchases.models import Purchase

            for purchase in Purchase.objects.filter(id__in=purchase_ids):
                purchase.calculate_total()

        self.stdout.write(
            self.style.SUCCESS(
                f'Recalculated {len(candidates)} item(s) in '
                f'{len(purchase_ids)} draft purchase(s).'
            )
        )
