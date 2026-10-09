from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from finance.models import FinanceTransaction, Payment
from sales.models import Sale, SaleReturn
from warehouses.models import Stock, StockMovement

SALE_REFERENCES = ('sale', 'sale_status_change', 'sale_status_rollback', 'sale_cancel')
RETURN_REFERENCES = ('sale_return',)


class Command(BaseCommand):
    help = (
        'Удалить данные о продажах (чеки, позиции, оплаты по ним, возвраты, движения остатков по продажам). '
        'Товары, склады, пользователи, закупки, смены и прочее не трогаются. '
        'Без --yes только показывает, что будет удалено.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--company-id', type=int, help='Только продажи этой компании (по умолчанию все)')
        parser.add_argument('--restore-stock', action='store_true',
                            help='Вернуть на склад товар, списанный этими продажами (по умолчанию остатки не меняются)')
        parser.add_argument('--yes', action='store_true', help='Действительно удалить (без него — только подсчёт)')

    def handle(self, *args, **options):
        sales = Sale.objects.all()
        returns = SaleReturn.objects.all()
        if options['company_id']:
            sales = sales.filter(company_id=options['company_id'])
            returns = returns.filter(company_id=options['company_id'])

        sale_ids = list(sales.values_list('id', flat=True))
        return_ids = list(returns.values_list('id', flat=True))
        payments = Payment.objects.filter(sale_id__in=sale_ids)
        transactions = FinanceTransaction.objects.filter(payment__in=payments)
        movements = self._movements(sale_ids, return_ids)

        self.stdout.write(
            f'Продаж: {len(sale_ids)}, возвратов: {len(return_ids)}, оплат: {payments.count()}, '
            f'кассовых операций по ним: {transactions.count()}, движений остатков: {movements.count()}.'
        )
        if not options['yes']:
            self.stdout.write('Ничего не удалено. Добавьте --yes, чтобы удалить.')
            return
        if not sale_ids and not return_ids:
            self.stdout.write('Удалять нечего.')
            return

        try:
            with transaction.atomic():
                if options['restore_stock']:
                    self._restore_stock(movements)
                movements.delete()
                transactions.delete()
                payments.delete()
                SaleReturn.objects.filter(id__in=return_ids).delete()
                Sale.objects.filter(id__in=sale_ids).delete()
        except Exception as error:  # откат всей операции — база остаётся как была
            raise CommandError(f'Не удалось удалить, ничего не изменено: {error}') from error

        self.stdout.write(self.style.SUCCESS('Данные о продажах удалены.'))

    @staticmethod
    def _movements(sale_ids, return_ids):
        sale_movements = StockMovement.objects.filter(reference_type__in=SALE_REFERENCES, reference_id__in=sale_ids)
        return_movements = StockMovement.objects.filter(reference_type__in=RETURN_REFERENCES, reference_id__in=return_ids)
        return StockMovement.objects.filter(id__in=list(sale_movements.values_list('id', flat=True))
                                            + list(return_movements.values_list('id', flat=True)))

    @staticmethod
    def _restore_stock(movements):
        """Откатываем действие движений: расход возвращаем на склад, приход (возврат/откат) списываем."""
        for movement in movements:
            delta = movement.quantity if movement.movement_type == 'out' else -movement.quantity
            stock, _ = Stock.objects.select_for_update().get_or_create(
                product_id=movement.product_id, warehouse_id=movement.warehouse_id,
            )
            stock.quantity += delta
            stock.save(update_fields=['quantity', 'updated_at'])
