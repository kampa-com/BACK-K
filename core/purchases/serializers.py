from rest_framework import serializers
from django.utils import timezone

from companies.utils import get_default_company
from purchases.models import Purchase, PurchaseItem, SupplierReturn, SupplierReturnItem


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


class PurchaseSerializer(serializers.ModelSerializer):
    """Serializer for purchase model."""
    items = PurchaseItemSerializer(many=True, read_only=False, required=False)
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
            'id', 'number', 'total_amount', 'paid_amount',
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

    def create(self, validated_data):
        items_data = validated_data.pop('items', [])
        validated_data.pop('use_driver', False)
        user = self.context['request'].user
        validated_data['created_by'] = user
        validated_data.setdefault('company', get_default_company())

        if validated_data.get('assigned_driver') and not validated_data.get('assigned_at'):
            validated_data['assigned_at'] = timezone.now()

        purchase = Purchase.objects.create(**validated_data)

        for item_data in items_data:
            PurchaseItem.objects.create(purchase=purchase, **item_data)

        purchase.calculate_total()
        return purchase

    def update(self, instance, validated_data):
        items_data = validated_data.pop('items', None)
        validated_data.pop('use_driver', False)

        if 'assigned_driver' in validated_data and validated_data.get('assigned_driver') and not instance.assigned_at:
            validated_data['assigned_at'] = timezone.now()

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        if items_data is not None:
            instance.items.all().delete()
            for item_data in items_data:
                PurchaseItem.objects.create(purchase=instance, **item_data)
            instance.calculate_total()

        return instance


class PurchaseListSerializer(serializers.ModelSerializer):
    """Simplified serializer for purchase list."""
    supplier_name = serializers.CharField(source='supplier.name', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    assigned_driver_name = serializers.CharField(source='assigned_driver.get_full_name', read_only=True)
    supplier_driver_name = serializers.SerializerMethodField()
    delivery_driver_name = serializers.SerializerMethodField()
    items = PurchaseItemSerializer(many=True, read_only=True)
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
    total = serializers.ReadOnlyField()

    class Meta:
        model = PurchaseItem
        fields = (
            'id', 'product_id', 'product_name', 'sku', 'barcode',
            'unit', 'unit_display', 'quantity', 'accepted_quantity',
            'returned_quantity', 'price', 'total'
        )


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
        validated_data.setdefault('company', get_default_company())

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
