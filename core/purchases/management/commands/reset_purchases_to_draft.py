from datetime import datetime, time
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date

from purchases.models import Purchase
from warehouses.models import Stock


class Command(BaseCommand):
    help = (
        'Return received purchases to draft and subtract their accepted quantities '
        'from current warehouse stock. Dry-run by default.'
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
            help='Limit purchases to one company.',
        )
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Apply the rollback. Without this flag only a preview is printed.',
        )

    def handle(self, *args, **options):
        since = parse_date(options['since'])
        if since is None:
            raise CommandError('--since must use YYYY-MM-DD format.')

        since_at = timezone.make_aware(datetime.combine(since, time.min))
        queryset = (
            Purchase.objects.filter(
                status='received',
                updated_at__gte=since_at,
            )
            .select_related('warehouse', 'company')
            .prefetch_related('items__product')
            .order_by('updated_at', 'id')
        )
        if options['company_id']:
            queryset = queryset.filter(company_id=options['company_id'])

        purchases = list(queryset)
        rollback_by_stock = self._collect_rollback_quantities(purchases)

        mode = 'APPLY' if options['apply'] else 'DRY RUN'
        self.stdout.write(
            f'{mode}: since={since.isoformat()}, purchases={len(purchases)}'
        )
        for purchase in purchases:
            self.stdout.write(
                f'  purchase={purchase.number} id={purchase.id} '
                f'updated_at={timezone.localtime(purchase.updated_at).isoformat()} '
                f'warehouse={purchase.warehouse_id}'
            )
            for item in purchase.items.all():
                if item.accepted_quantity > 0:
                    self.stdout.write(
                        f'    product={item.product_id} "{item.product.name}": '
                        f'stock -{item.accepted_quantity}'
                    )

        if not options['apply']:
            self.stdout.write(
                self.style.WARNING(
                    'No data changed. Run again with --apply after reviewing the preview.'
                )
            )
            return

        with transaction.atomic():
            self._validate_and_lock_stocks(rollback_by_stock)
            for purchase in purchases:
                locked_purchase = Purchase.objects.select_for_update().get(pk=purchase.pk)
                if locked_purchase.status != 'received':
                    raise CommandError(
                        f'Purchase {locked_purchase.number} is no longer received. Nothing was changed.'
                    )

                locked_purchase.rollback_received_state(
                    user=locked_purchase.received_by or locked_purchase.created_by,
                    target_status='draft',
                )
                locked_purchase.assigned_driver = None
                locked_purchase.assigned_at = None
                locked_purchase.delivery_started_at = None
                locked_purchase.arrived_at = None
                locked_purchase.driver_note = ''
                locked_purchase.warehouse_note = ''
                locked_purchase.save(
                    update_fields=[
                        'assigned_driver',
                        'assigned_at',
                        'delivery_started_at',
                        'arrived_at',
                        'driver_note',
                        'warehouse_note',
                    ]
                )

        self.stdout.write(
            self.style.SUCCESS(
                f'Returned {len(purchases)} purchase(s) to draft and rolled back stock.'
            )
        )

    @staticmethod
    def _collect_rollback_quantities(purchases):
        rollback_by_stock = {}
        for purchase in purchases:
            for item in purchase.items.all():
                quantity = item.accepted_quantity or Decimal('0.00')
                if quantity <= 0:
                    continue
                key = (purchase.warehouse_id, item.product_id)
                rollback_by_stock[key] = rollback_by_stock.get(key, Decimal('0.00')) + quantity
        return rollback_by_stock

    @staticmethod
    def _validate_and_lock_stocks(rollback_by_stock):
        for (warehouse_id, product_id), rollback_quantity in rollback_by_stock.items():
            stock = (
                Stock.objects.select_for_update()
                .filter(warehouse_id=warehouse_id, product_id=product_id)
                .first()
            )
            if stock is None:
                raise CommandError(
                    f'Stock not found: warehouse={warehouse_id}, product={product_id}. '
                    'Nothing was changed.'
                )
            if stock.available < rollback_quantity:
                raise CommandError(
                    f'Not enough available stock for rollback: warehouse={warehouse_id}, '
                    f'product={product_id}, available={stock.available}, '
                    f'required={rollback_quantity}. Nothing was changed.'
                )
