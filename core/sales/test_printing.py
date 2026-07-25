from decimal import Decimal
from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework_simplejwt.tokens import AccessToken

from companies.models import Company
from sales.models import Sale, SaleItem
from sales.printing import format_receipt_text, prepare_sale_data_json
from warehouses.models import Warehouse
from products.models import Product, Category

User = get_user_model()


class ReceiptPrintingTestCase(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="Тестовая Компания", inn="1234567890")
        self.cashier = User.objects.create_user(
            email="cashier@test.com",
            password="password123",
            first_name="Кассир",
            last_name="Иванов",
            company=self.company,
            role="cashier"
        )
        self.warehouse = Warehouse.objects.create(name="Основной склад", company=self.company)
        self.category = Category.objects.create(name="Продукты", company=self.company)
        self.product = Product.objects.create(
            name="Сок Яблочный 1Л",
            category=self.category,
            company=self.company,
            selling_price=Decimal("120.00"),
            purchase_price=Decimal("80.00")
        )
        self.sale = Sale.objects.create(
            number="SL-TEST-001",
            date="2026-07-22",
            company=self.company,
            warehouse=self.warehouse,
            cashier=self.cashier,
            created_by=self.cashier,
            payment_type="cash",
            total_amount=Decimal("240.00"),
            paid_amount=Decimal("240.00")
        )
        self.sale_item = SaleItem.objects.create(
            sale=self.sale,
            product=self.product,
            quantity=Decimal("2.00"),
            price=Decimal("120.00")
        )

    def test_format_receipt_text(self):
        receipt_text = format_receipt_text(self.sale)
        self.assertIn("ТЕСТОВАЯ КОМПАНИЯ", receipt_text)
        self.assertIn("SL-TEST-001", receipt_text)
        self.assertIn("Сок Яблочный 1Л", receipt_text)
        self.assertIn("240.00 сом", receipt_text)
        self.assertIn("СПАСИБО ЗА ПОКУПКУ!", receipt_text)

    def test_prepare_sale_data_json(self):
        json_data = prepare_sale_data_json(self.sale)
        self.assertEqual(json_data["number"], "SL-TEST-001")
        self.assertEqual(json_data["total_amount"], 240.0)
        self.assertEqual(len(json_data["items"]), 1)
        self.assertEqual(json_data["items"][0]["product_name"], "Сок Яблочный 1Л")

    def test_jwt_token_generation_for_cashier(self):
        token = AccessToken.for_user(self.cashier)
        self.assertEqual(int(token["user_id"]), self.cashier.id)
