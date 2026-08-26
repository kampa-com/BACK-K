from decimal import Decimal

from rest_framework import serializers
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from companies.utils import get_request_company
from counterparties.models import Supplier
from products.models import Product, ProductPackage
from purchases.models import Purchase, PurchaseItem, PurchaseItemPackage, SupplierReturn, SupplierReturnItem
from utils.money import validate_money_fits
from utils.tenancy import CompanyScopedPrimaryKeyRelatedField
from warehouses.models import Warehouse


SUPPLIER_DRIVER_PREFIX = '[supplier_driver]'


def parse_supplier_driver_note(note):
    note = note or ''
    if not note.startswith(SUPPLIER_DRIVER_PREFIX):
        return {'supplier_driver_name': '', 'supplier_driver_phone': '', 'note': note}

    lines = note.splitlines()
    header = lines[0]
    body = '\n'.join(lines[1:]).strip()

    payload = header[len(SUPPLIER_DRIVER_PREFIX):].strip()
    values = {'supplier_driver_name': '', 'supplier_driver_phone': '', 'note': body}
    for chunk in payload.split(';'):
        if '=' not in chunk:
            continue
        key, value = chunk.split('=', 1)
        key = key.strip()
        value = value.strip()
        if key == 'name':
            values['supplier_driver_name'] = value
        elif key == 'phone':
            values['supplier_driver_phone'] = value
    return values


def build_supplier_driver_note(name='', phone='', note=''):
    if not name and not phone:
        return (note or '').strip()

    header = f'{SUPPLIER_DRIVER_PREFIX} name={name.strip()}; phone={phone.strip()}'
    body = (note or '').strip()
    return f'{header}\n{body}'.strip()


def update_supplier_driver_note(existing_note, note=None, name=None, phone=None):
    meta = parse_supplier_driver_note(existing_note)
    return build_supplier_driver_note(
        name=meta['supplier_driver_name'] if name is None else name,
        phone=meta['supplier_driver_phone'] if phone is None else phone,
        note=meta['note'] if note is None else note,
    )


class PurchaseItemSerializer(serializers.ModelSerializer):
    """Serializer for purchase item model."""
    product = CompanyScopedPrimaryKeyRelatedField(queryset=Product.objects.all())
    product_name = serializers.CharField(source='product.name', read_only=True)
    sku = serializers.CharField(source='product.sku', read_only=True)
    barcode = serializers.CharField(source='product.barcode', read_only=True)
    unit = serializers.CharField(source='product.unit', read_only=True)
    unit_display = serializers.CharField(source='product.get_unit_display', read_only=True)
    total = serializers.ReadOnlyField()

    class Meta:
        model = PurchaseItem
        fields = (
            'id', 'purchase', 'product', 'product_name', 'sku', 'barcode',
            'unit', 'unit_display', 'quantity', 'accepted_quantity',
            'returned_quantity', 'price', 'total'
        )
        read_only_fields = ('id', 'purchase', 'accepted_quantity', 'returned_quantity')
        extra_kwargs = {
            'price': {'required': False},
        }

    def validate_price(self, value):
        if value <= 0:
            raise serializers.ValidationError('Цена должна быть больше нуля.')
        return value


class PackageAwarePurchaseItemSerializer(PurchaseItemSerializer):
    package = CompanyScopedPrimaryKeyRelatedField(
        queryset=ProductPackage.objects.filter(is_active=True),
        company_field='product__company',
        required=False,
        allow_null=True,
        write_only=True,
    )
    package_id = serializers.IntegerField(source='package_selection.package_id', read_only=True)
    package_name = serializers.CharField(source='package_selection.package.name', read_only=True)
    package_quantity = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, allow_null=True)
    package_units_count = serializers.DecimalField(
        source='package_selection.package.units_count',
        max_digits=12,
        decimal_places=2,
        read_only=True,
    )
    package_price = serializers.SerializerMethodField()

    class Meta(PurchaseItemSerializer.Meta):
        fields = PurchaseItemSerializer.Meta.fields + (
            'package', 'package_id', 'package_name', 'package_quantity',
            'package_units_count', 'package_price'
        )
        extra_kwargs = {
            **PurchaseItemSerializer.Meta.extra_kwargs,
            'quantity': {'required': False},
        }

    def validate(self, attrs):
        package = attrs.get('package')
        package_quantity = attrs.get('package_quantity')

        product = attrs.get('product')
        if not product:
            raise serializers.ValidationError({'product': 'Укажите товар.'})

        quantity = attrs.get('quantity')
        if package:
            if package.product_id != product.id:
                raise serializers.ValidationError({'package': 'Выбранная упаковка не принадлежит товару.'})
            if package_quantity is None or package_quantity <= 0:
                raise serializers.ValidationError({'package_quantity': 'Количество упаковок должно быть больше нуля.'})
            attrs['quantity'] = package.units_count * package_quantity
        elif quantity is None or quantity <= 0:
            raise serializers.ValidationError({'quantity': 'Количество должно быть больше нуля.'})

        return attrs

    def get_package_price(self, obj):
        selection = getattr(obj, 'package_selection', None)
        if not selection:
            return None
        return obj.price * selection.package.units_count

    def to_representation(self, instance):
        data = super().to_representation(instance)
        selection = getattr(instance, 'package_selection', None)
        if selection:
            data['package_quantity'] = f'{selection.package_quantity:.2f}'
        return data


class PurchaseSerializer(serializers.ModelSerializer):
    """Serializer for purchase model."""
    items = PackageAwarePurchaseItemSerializer(many=True, read_only=False, required=False)
    # Поставщик, склад и водитель — только свои: иначе приход оседал фантомным
    # товаром в остатках другого арендатора, а долг вешался на его поставщика.
    supplier = CompanyScopedPrimaryKeyRelatedField(queryset=Supplier.objects.all())
    warehouse = CompanyScopedPrimaryKeyRelatedField(queryset=Warehouse.objects.all())
    assigned_driver = CompanyScopedPrimaryKeyRelatedField(
        queryset=User.objects.all(), required=False, allow_null=True,
    )
    supplier_name = serializers.CharField(source='supplier.name', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    assigned_driver_name = serializers.CharField(source='assigned_driver.get_full_name', read_only=True)
    supplier_driver_name = serializers.SerializerMethodField()
    supplier_driver_phone = serializers.SerializerMethodField()
    delivery_driver_name = serializers.SerializerMethodField()
    use_driver = serializers.BooleanField(write_only=True, required=False, default=False)
    received_by_name = serializers.CharField(source='received_by.get_full_name', read_only=True)
    balance = serializers.ReadOnlyField()

    class Meta:
        model = Purchase
        fields = (
            'id', 'number', 'date', 'company', 'supplier', 'supplier_name',
            'warehouse', 'warehouse_name', 'status', 'status_display',
            'payment_type', 'on_credit', 'assigned_driver', 'assigned_driver_name',
            'use_driver',
            'supplier_driver_name', 'supplier_driver_phone', 'delivery_driver_name', 'assigned_at',
            'delivery_started_at', 'arrived_at', 'received_at',
            'received_by', 'received_by_name', 'driver_note', 'warehouse_note',
            'total_amount', 'paid_amount', 'balance', 'note',
            'created_at', 'updated_at', 'created_by', 'created_by_name', 'items'
        )
        read_only_fields = (
            'id', 'number', 'status', 'total_amount', 'paid_amount',
            'created_at', 'updated_at', 'created_by', 'company',
            'assigned_at', 'delivery_started_at', 'arrived_at', 'received_at',
            'received_by'
        )

    def get_supplier_driver_name(self, obj):
        return parse_supplier_driver_note(obj.driver_note)['supplier_driver_name']

    def get_supplier_driver_phone(self, obj):
        return parse_supplier_driver_note(obj.driver_note)['supplier_driver_phone']

    def get_delivery_driver_name(self, obj):
        if obj.assigned_driver:
            return obj.assigned_driver.get_full_name()
        return self.get_supplier_driver_name(obj)

    def validate_assigned_driver(self, value):
        if value and value.role != 'driver':
            raise serializers.ValidationError('У выбранного пользователя должна быть роль driver.')
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        items_data = attrs.get('items')
        if items_data:
            total = Decimal('0.00')
            for item in items_data:
                price = item.get('price')
                if price is None:
                    price = item['product'].purchase_price
                total += Decimal(item['quantity']) * Decimal(price)
            validate_money_fits(total, field='items', label='Сумма закупки')
        return attrs

    def create(self, validated_data):
        items_data = validated_data.pop('items', [])
        validated_data.pop('use_driver', False)
        user = self.context['request'].user
        validated_data['created_by'] = user
        validated_data.setdefault('company', get_request_company(self.context.get('request')))

        if validated_data.get('assigned_driver') and not validated_data.get('assigned_at'):
            validated_data['assigned_at'] = timezone.now()

        purchase = Purchase.objects.create(**validated_data)

        for item_data in items_data:
            package = item_data.pop('package', None)
            package_quantity = item_data.pop('package_quantity', None)
            if item_data.get('price') is None:
                item_data['price'] = package.purchase_price / package.units_count if package else item_data['product'].purchase_price
            purchase_item = PurchaseItem.objects.create(purchase=purchase, **item_data)
            if package:
                PurchaseItemPackage.objects.create(
                    purchase_item=purchase_item,
                    package=package,
                    package_quantity=package_quantity,
                )

        purchase.calculate_total()
        return purchase

    @staticmethod
    def _item_identity(item_data):
        package = item_data.get('package')
        return {
            'product_id': item_data['product'].id,
            'quantity': item_data.get('quantity'),
            'package_id': package.id if package else None,
            'package_quantity': item_data.get('package_quantity'),
        }

    @staticmethod
    def _existing_item_identity(item):
        selection = getattr(item, 'package_selection', None)
        return {
            'product_id': item.product_id,
            'quantity': item.quantity,
            'package_id': selection.package_id if selection else None,
            'package_quantity': selection.package_quantity if selection else None,
        }

    def _is_price_only_items_update(self, instance, items_data):
        existing_items = list(
            instance.items.select_related('product', 'package_selection__package').order_by('id')
        )
        if len(existing_items) != len(items_data):
            return False

        return all(
            self._existing_item_identity(existing_item) == self._item_identity(item_data)
            for existing_item, item_data in zip(existing_items, items_data)
        )

    @staticmethod
    def _calculate_received_total(instance):
        total = Decimal('0.00')
        for item in PurchaseItem.objects.filter(purchase=instance):
            accepted_quantity = item.accepted_quantity
            if accepted_quantity == 0 and item.returned_quantity == 0:
                accepted_quantity = item.quantity
            total += accepted_quantity * item.price
        instance.total_amount = total
        instance.save(update_fields=['total_amount'])
        return total

    def _update_item_prices(self, instance, items_data):
        existing_items = list(instance.items.order_by('id'))
        for existing_item, item_data in zip(existing_items, items_data):
            package = item_data.get('package')
            price = item_data.get('price')
            if price is None:
                price = package.purchase_price / package.units_count if package else item_data['product'].purchase_price
            if existing_item.price != price:
                existing_item.price = price
                existing_item.save(update_fields=['price'])

        if instance.status == 'received':
            self._calculate_received_total(instance)
        else:
            instance.calculate_total()

    @staticmethod
    def _received_quantity_for_item(item):
        if item.accepted_quantity != 0 or item.returned_quantity != 0:
            return item.accepted_quantity
        return item.quantity

    @staticmethod
    def _add_quantity(quantities, warehouse_id, product_id, quantity):
        key = (warehouse_id, product_id)
        quantities[key] = quantities.get(key, Decimal('0.00')) + quantity

    def _sync_received_purchase_stock_delta(self, instance, previous_warehouse, items_data, user):
        from warehouses.models import Stock, StockMovement

        old_quantities = {}
        for item in instance.items.select_related('product'):
            quantity = self._received_quantity_for_item(item)
            if quantity:
                self._add_quantity(old_quantities, previous_warehouse.id, item.product_id, quantity)

        new_quantities = {}
        for item_data in items_data:
            quantity = item_data['quantity']
            if quantity:
                self._add_quantity(new_quantities, instance.warehouse_id, item_data['product'].id, quantity)

        deltas = {}
        for key, quantity in old_quantities.items():
            deltas[key] = deltas.get(key, Decimal('0.00')) - quantity
        for key, quantity in new_quantities.items():
            deltas[key] = deltas.get(key, Decimal('0.00')) + quantity

        for (warehouse_id, product_id), delta in deltas.items():
            if delta >= 0:
                continue
            stock = Stock.objects.select_for_update().filter(
                warehouse_id=warehouse_id,
                product_id=product_id,
            ).first()
            available_quantity = stock.available if stock else Decimal('0.00')
            required_quantity = -delta
            if not stock or available_quantity < required_quantity:
                raise serializers.ValidationError({
                    'items': (
                        'Not enough stock to reduce received purchase quantity. '
                        f'Available: {available_quantity}, required: {required_quantity}.'
                    )
                })

        for (warehouse_id, product_id), delta in deltas.items():
            if delta == 0:
                continue
            stock, _ = Stock.objects.select_for_update().get_or_create(
                warehouse_id=warehouse_id,
                product_id=product_id,
            )
            if delta > 0:
                stock.quantity += delta
                movement_type = 'in'
                movement_quantity = delta
            else:
                stock.quantity += delta
                movement_type = 'out'
                movement_quantity = -delta
            stock.save(update_fields=['quantity', 'updated_at'])
            StockMovement.objects.create(
                product_id=product_id,
                warehouse_id=warehouse_id,
                movement_type=movement_type,
                quantity=movement_quantity,
                reference_type='purchase_receipt_adjustment',
                reference_id=instance.id,
                note=f'Purchase {instance.number} received edit delta',
                created_by=user,
            )

    def _replace_received_items_without_rollback(self, instance, previous_warehouse, items_data, user):
        with transaction.atomic():
            self._sync_received_purchase_stock_delta(instance, previous_warehouse, items_data, user)
            instance.items.all().delete()
            instance._delete_auto_supplier_returns()
            for item_data in items_data:
                package = item_data.pop('package', None)
                package_quantity = item_data.pop('package_quantity', None)
                if item_data.get('price') is None:
                    item_data['price'] = package.purchase_price / package.units_count if package else item_data['product'].purchase_price
                quantity = item_data['quantity']
                purchase_item = PurchaseItem.objects.create(
                    purchase=instance,
                    accepted_quantity=quantity,
                    returned_quantity=Decimal('0.00'),
                    **item_data,
                )
                if package:
                    PurchaseItemPackage.objects.create(
                        purchase_item=purchase_item,
                        package=package,
                        package_quantity=package_quantity,
                    )
            self._calculate_received_total(instance)

    def update(self, instance, validated_data):
        items_data = validated_data.pop('items', None)
        validated_data.pop('use_driver', False)
        user = self.context['request'].user

        previous_warehouse = instance.warehouse
        warehouse_will_change = 'warehouse' in validated_data and validated_data.get('warehouse') != instance.warehouse
        price_only_items_update = (
            items_data is not None
            and not warehouse_will_change
            and self._is_price_only_items_update(instance, items_data)
        )

        with transaction.atomic():
            if 'assigned_driver' in validated_data and validated_data.get('assigned_driver') and not instance.assigned_at:
                validated_data['assigned_at'] = timezone.now()

            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()

            if price_only_items_update:
                self._update_item_prices(instance, items_data)
            elif items_data is not None and instance.status == 'received':
                self._replace_received_items_without_rollback(instance, previous_warehouse, items_data, user)
            elif warehouse_will_change and instance.status == 'received':
                current_items_data = [
                    {
                        'product': item.product,
                        'quantity': self._received_quantity_for_item(item),
                    }
                    for item in instance.items.select_related('product')
                ]
                self._sync_received_purchase_stock_delta(instance, previous_warehouse, current_items_data, user)
            elif items_data is not None:
                instance.items.all().delete()
                for item_data in items_data:
                    package = item_data.pop('package', None)
                    package_quantity = item_data.pop('package_quantity', None)
                    if item_data.get('price') is None:
                        item_data['price'] = package.purchase_price / package.units_count if package else item_data['product'].purchase_price
                    purchase_item = PurchaseItem.objects.create(purchase=instance, **item_data)
                    if package:
                        PurchaseItemPackage.objects.create(
                            purchase_item=purchase_item,
                            package=package,
                            package_quantity=package_quantity,
                        )
                instance.calculate_total()

        return instance


class PurchaseStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=[
            choice for choice in Purchase.STATUS_CHOICES
            if choice[0] not in Purchase.FINAL_STATUSES
        ]
    )


class PurchaseListSerializer(serializers.ModelSerializer):
    """Simplified serializer for purchase list."""
    supplier_name = serializers.CharField(source='supplier.name', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    assigned_driver_name = serializers.CharField(source='assigned_driver.get_full_name', read_only=True)
    supplier_driver_name = serializers.SerializerMethodField()
    delivery_driver_name = serializers.SerializerMethodField()
    items = PackageAwarePurchaseItemSerializer(many=True, read_only=True)
    balance = serializers.ReadOnlyField()

    class Meta:
        model = Purchase
        fields = (
            'id', 'number', 'date', 'supplier_name', 'warehouse_name', 'status', 'status_display',
            'payment_type', 'on_credit', 'assigned_driver_name', 'supplier_driver_name',
            'delivery_driver_name', 'total_amount', 'paid_amount', 'balance', 'items'
        )

    def get_supplier_driver_name(self, obj):
        return parse_supplier_driver_note(obj.driver_note)['supplier_driver_name']

    def get_delivery_driver_name(self, obj):
        if obj.assigned_driver:
            return obj.assigned_driver.get_full_name()
        return self.get_supplier_driver_name(obj)


class AssignDriverSerializer(serializers.Serializer):
    """Assign driver to purchase."""
    driver_id = serializers.IntegerField(required=False)
    supplier_driver_name = serializers.CharField(required=False, allow_blank=True)
    supplier_driver_phone = serializers.CharField(required=False, allow_blank=True)
    note = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        driver_id = attrs.get('driver_id')
        supplier_driver_name = (attrs.get('supplier_driver_name') or '').strip()

        if not driver_id and not supplier_driver_name:
            raise serializers.ValidationError({'driver_id': 'Укажите нашего водителя или водителя поставщика.'})
        if driver_id and supplier_driver_name:
            raise serializers.ValidationError({'driver_id': 'Выберите только один вариант водителя.'})
        return attrs


class DeliveryStatusSerializer(serializers.Serializer):
    """Driver or warehouse status note serializer."""
    note = serializers.CharField(required=False, allow_blank=True)


class PurchaseReceiveItemSerializer(serializers.Serializer):
    """Quantity accepted by warehouse for one purchase line."""
    item_id = serializers.IntegerField()
    accepted_quantity = serializers.DecimalField(max_digits=12, decimal_places=2)

    def validate_accepted_quantity(self, value):
        if value < 0:
            raise serializers.ValidationError('Количество не может быть меньше нуля.')
        return value


class PurchaseReceiveSerializer(serializers.Serializer):
    """Warehouse receive payload with optional partial returns."""
    note = serializers.CharField(required=False, allow_blank=True)
    items = PurchaseReceiveItemSerializer(many=True, required=False)

    def validate(self, attrs):
        purchase = self.context['purchase']
        purchase_items = {item.id: item for item in purchase.items.all()}
        seen_item_ids = set()
        accepted_quantities = {}

        for row in attrs.get('items', []):
            item_id = row['item_id']
            accepted_quantity = row['accepted_quantity']

            if item_id in seen_item_ids:
                raise serializers.ValidationError({'items': f'Позиция {item_id} указана несколько раз.'})
            if item_id not in purchase_items:
                raise serializers.ValidationError({'items': f'Позиция {item_id} не относится к этой закупке.'})

            item = purchase_items[item_id]
            if accepted_quantity > item.quantity:
                raise serializers.ValidationError({
                    'items': f'Принятое количество больше заявки для товара "{item.product.name}". '
                             f'В заявке: {item.quantity}, принято: {accepted_quantity}.'
                })

            seen_item_ids.add(item_id)
            accepted_quantities[item_id] = accepted_quantity

        attrs['accepted_quantities'] = accepted_quantities
        return attrs


class InvoiceCompanySerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(read_only=True)
    legal_name = serializers.CharField(read_only=True)
    inn = serializers.CharField(read_only=True)
    address = serializers.CharField(read_only=True)
    phone = serializers.CharField(read_only=True)
    email = serializers.EmailField(read_only=True)
    website = serializers.URLField(read_only=True)


class InvoiceCounterpartySerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(read_only=True)
    legal_name = serializers.CharField(read_only=True)
    inn = serializers.CharField(read_only=True)
    contact_person = serializers.CharField(read_only=True)
    phone = serializers.CharField(read_only=True)
    email = serializers.EmailField(read_only=True)
    address = serializers.CharField(read_only=True)


class InvoiceWarehouseSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(read_only=True)
    address = serializers.CharField(read_only=True)


class PurchaseInvoiceItemSerializer(serializers.ModelSerializer):
    product_id = serializers.IntegerField(source='product.id', read_only=True)
    product_name = serializers.CharField(source='product.name', read_only=True)
    sku = serializers.CharField(source='product.sku', read_only=True)
    barcode = serializers.CharField(source='product.barcode', read_only=True)
    unit = serializers.CharField(source='product.unit', read_only=True)
    unit_display = serializers.CharField(source='product.get_unit_display', read_only=True)
    package_name = serializers.CharField(source='package_selection.package.name', read_only=True)
    package_quantity = serializers.SerializerMethodField()
    package_units_count = serializers.DecimalField(
        source='package_selection.package.units_count',
        max_digits=12,
        decimal_places=2,
        read_only=True,
    )
    package_price = serializers.SerializerMethodField()
    total = serializers.ReadOnlyField()

    class Meta:
        model = PurchaseItem
        fields = (
            'id', 'product_id', 'product_name', 'sku', 'barcode',
            'unit', 'unit_display', 'package_name', 'package_quantity',
            'package_units_count', 'package_price', 'quantity', 'accepted_quantity',
            'returned_quantity', 'price', 'total'
        )

    def get_package_quantity(self, obj):
        selection = getattr(obj, 'package_selection', None)
        if not selection:
            return None
        return f'{selection.package_quantity:.2f}'

    def get_package_price(self, obj):
        selection = getattr(obj, 'package_selection', None)
        if not selection:
            return None
        return obj.price * selection.package.units_count


class PurchaseInvoiceSerializer(serializers.ModelSerializer):
    document_type = serializers.SerializerMethodField()
    title = serializers.SerializerMethodField()
    counterparty_label = serializers.SerializerMethodField()
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    company = InvoiceCompanySerializer(read_only=True)
    counterparty = InvoiceCounterpartySerializer(source='supplier', read_only=True)
    warehouse = InvoiceWarehouseSerializer(read_only=True)
    items = PurchaseInvoiceItemSerializer(many=True, read_only=True)
    balance = serializers.ReadOnlyField()
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    assigned_driver_name = serializers.CharField(source='assigned_driver.get_full_name', read_only=True)
    supplier_driver_name = serializers.SerializerMethodField()
    delivery_driver_name = serializers.SerializerMethodField()
    received_by_name = serializers.CharField(source='received_by.get_full_name', read_only=True)
    generated_at = serializers.SerializerMethodField()
    signatures = serializers.SerializerMethodField()

    class Meta:
        model = Purchase
        fields = (
            'document_type', 'title', 'id', 'number', 'date',
            'status', 'status_display', 'payment_type', 'on_credit', 'company', 'counterparty_label',
            'counterparty', 'warehouse', 'items', 'assigned_driver_name',
            'supplier_driver_name', 'delivery_driver_name',
            'assigned_at', 'delivery_started_at', 'arrived_at',
            'received_at', 'received_by_name', 'driver_note',
            'warehouse_note', 'total_amount', 'paid_amount', 'balance',
            'note', 'created_by_name', 'created_at', 'generated_at',
            'signatures'
        )

    def get_document_type(self, obj):
        return 'purchase_supply'

    def get_title(self, obj):
        return 'Накладная на поставку'

    def get_counterparty_label(self, obj):
        return 'Поставщик'

    def get_generated_at(self, obj):
        return timezone.localtime(timezone.now())

    def get_supplier_driver_name(self, obj):
        return parse_supplier_driver_note(obj.driver_note)['supplier_driver_name']

    def get_delivery_driver_name(self, obj):
        if obj.assigned_driver:
            return obj.assigned_driver.get_full_name()
        return self.get_supplier_driver_name(obj)

    def get_signatures(self, obj):
        return {
            'supplier': '',
            'driver': self.get_delivery_driver_name(obj),
            'accepted_by': obj.received_by.get_full_name() if obj.received_by else '',
        }


class SupplierReturnItemSerializer(serializers.ModelSerializer):
    product = CompanyScopedPrimaryKeyRelatedField(queryset=Product.objects.all())
    product_name = serializers.CharField(source='product.name', read_only=True)
    sku = serializers.CharField(source='product.sku', read_only=True)
    barcode = serializers.CharField(source='product.barcode', read_only=True)
    unit = serializers.CharField(source='product.unit', read_only=True)
    unit_display = serializers.CharField(source='product.get_unit_display', read_only=True)
    total = serializers.ReadOnlyField()

    class Meta:
        model = SupplierReturnItem
        fields = (
            'id', 'supplier_return', 'product', 'product_name', 'sku', 'barcode',
            'unit', 'unit_display', 'quantity', 'price', 'reason', 'total'
        )
        read_only_fields = ('id', 'supplier_return')
        extra_kwargs = {
            'price': {'required': False},
        }

    def validate_quantity(self, value):
        if value <= 0:
            raise serializers.ValidationError('Количество должно быть больше нуля.')
        return value


class SupplierReturnSerializer(serializers.ModelSerializer):
    items = SupplierReturnItemSerializer(many=True, required=False)
    supplier = CompanyScopedPrimaryKeyRelatedField(queryset=Supplier.objects.all())
    warehouse = CompanyScopedPrimaryKeyRelatedField(queryset=Warehouse.objects.all())
    supplier_name = serializers.CharField(source='supplier.name', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    confirmed_by_name = serializers.CharField(source='confirmed_by.get_full_name', read_only=True)

    class Meta:
        model = SupplierReturn
        fields = (
            'id', 'number', 'date', 'company', 'supplier', 'supplier_name',
            'warehouse', 'warehouse_name', 'status', 'status_display',
            'total_amount', 'note', 'confirmed_at', 'confirmed_by',
            'confirmed_by_name', 'created_at', 'updated_at', 'created_by',
            'created_by_name', 'items'
        )
        read_only_fields = (
            'id', 'number', 'company', 'status', 'total_amount',
            'confirmed_at', 'confirmed_by', 'created_at', 'updated_at',
            'created_by'
        )

    def create(self, validated_data):
        items_data = validated_data.pop('items', [])
        user = self.context['request'].user
        validated_data['created_by'] = user
        validated_data.setdefault('company', get_request_company(self.context.get('request')))

        supplier_return = SupplierReturn.objects.create(**validated_data)
        for item_data in items_data:
            if item_data.get('price') is None:
                item_data['price'] = item_data['product'].purchase_price
            SupplierReturnItem.objects.create(supplier_return=supplier_return, **item_data)
        supplier_return.calculate_total()
        return supplier_return

    def update(self, instance, validated_data):
        if instance.status != 'draft':
            raise serializers.ValidationError('Изменять можно только черновик возврата поставщику.')

        items_data = validated_data.pop('items', None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        if items_data is not None:
            instance.items.all().delete()
            for item_data in items_data:
                if item_data.get('price') is None:
                    item_data['price'] = item_data['product'].purchase_price
                SupplierReturnItem.objects.create(supplier_return=instance, **item_data)
            instance.calculate_total()

        return instance


class SupplierReturnListSerializer(serializers.ModelSerializer):
    supplier_name = serializers.CharField(source='supplier.name', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = SupplierReturn
        fields = (
            'id', 'number', 'date', 'supplier_name', 'warehouse_name',
            'status', 'status_display', 'total_amount', 'confirmed_at'
        )
