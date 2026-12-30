from rest_framework import serializers
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from accounts.models import User
from companies.utils import get_request_company
from counterparties.models import Customer
from products.models import Product, ProductPackage
from sales.models import Sale, SaleExpense, SaleItem, SaleItemPackage, SaleReturn, SaleReturnItem
from sales.stock import validate_stock_availability
from utils.money import validate_money_fits
from utils.tenancy import CompanyScopedPrimaryKeyRelatedField
from warehouses.models import Stock, StockMovement, Warehouse


def validate_sale_stock_availability(warehouse, items_data, instance=None):
    if not instance or warehouse != instance.warehouse:
        validate_stock_availability(warehouse, items_data)
        return

    existing_quantities = {
        row['product']: row['quantity']
        for row in instance.items.values('product').annotate(quantity=Sum('quantity'))
    }
    requested_quantities = {}
    products = {}
    for item in items_data:
        product = item['product']
        requested_quantities[product.id] = (
            requested_quantities.get(product.id, Decimal('0.00')) + item['quantity']
        )
        products[product.id] = product

    delta_items = []
    for product_id, requested_quantity in requested_quantities.items():
        delta_quantity = requested_quantity - existing_quantities.get(product_id, Decimal('0.00'))
        if delta_quantity > 0:
            delta_items.append({
                'product': products[product_id],
                'quantity': delta_quantity,
            })

    validate_stock_availability(warehouse, delta_items)


def get_visible_company_ids_for_user(user):
    """Компании, чьи данные пользователь вправе видеть.

    У сотрудника это ровно его компания; у super_admin — все (он владелец сервиса).
    """
    if getattr(user, 'is_super_admin', False):
        from companies.models import Company

        return list(Company.objects.values_list('id', flat=True))

    company_id = getattr(user, 'company_id', None)
    return [company_id] if company_id else []


def resolve_sale_price_type(customer=None, assigned_agent=None):
    if assigned_agent and getattr(assigned_agent, 'role', None) == 'agent':
        return assigned_agent.agent_price_type
    if customer:
        return customer.price_type
    return 'standard'


class SaleItemSerializer(serializers.ModelSerializer):
    """Serializer for sale item model."""
    id = serializers.IntegerField(required=False)
    # Товар только своей компании: обычный PrimaryKeyRelatedField принимал любой
    # существующий id и позволял продать товар чужого арендатора.
    product = CompanyScopedPrimaryKeyRelatedField(
        queryset=Product.objects.all(),
        required=False,
    )
    product_name = serializers.CharField(source='product.name', read_only=True)
    barcode = serializers.CharField(source='product.barcode', read_only=True)
    unit = serializers.CharField(source='product.unit', read_only=True)
    unit_display = serializers.CharField(source='product.get_unit_display', read_only=True)
    product_barcode = serializers.CharField(write_only=True, required=False, allow_blank=False)
    total = serializers.ReadOnlyField()

    class Meta:
        model = SaleItem
        fields = (
            'id', 'sale', 'product', 'product_name', 'barcode',
            'product_barcode', 'unit', 'unit_display', 'quantity', 'price', 'total'
        )
        read_only_fields = ('sale',)
        extra_kwargs = {
            'price': {'required': False},
        }

    def validate(self, attrs):
        product = attrs.get('product')
        barcode = attrs.pop('product_barcode', None)

        if not product and not barcode:
            raise serializers.ValidationError({
                'product': 'Укажите товар или штрих-код.'
            })

        if barcode:
            from products.models import ProductPackage
            # Штрих-код ищем только среди товаров своей компании: иначе
            # сканирование чужого кода снова уводило продажу к другому арендатору.
            barcode_product, _, weight_kg = Product.find_by_barcode(
                barcode, company=self._request_company()
            )
            if not barcode_product:
                raise serializers.ValidationError({
                    'product_barcode': 'Товар с таким штрих-кодом не найден.'
                })

            if product and product != barcode_product:
                raise serializers.ValidationError({
                    'product_barcode': 'Штрих-код не соответствует выбранному товару.'
                })

            product = barcode_product

            # Auto-fill quantity from weight barcode (scales EAN-13 format 22XXXXXWWWWWC)
            if weight_kg is not None and attrs.get('quantity') is None:
                attrs['quantity'] = weight_kg

        if product and not product.is_active:
            raise serializers.ValidationError({
                'product': 'Нельзя продавать неактивный товар.'
            })

        attrs['product'] = product

        if attrs.get('quantity') is not None and attrs['quantity'] <= 0:
            raise serializers.ValidationError({
                'quantity': 'Количество должно быть больше нуля.'
            })

        if attrs.get('price') is not None and attrs['price'] <= 0:
            # Ноль — товар уходит бесплатно, минус — выручка уезжает в минус,
            # а склад в обоих случаях списывается.
            raise serializers.ValidationError({
                'price': 'Цена должна быть больше нуля.'
            })

        return attrs

    def _request_company(self):
        request = self.context.get('request')
        return getattr(getattr(request, 'user', None), 'company', None)


class PackageAwareSaleItemSerializer(SaleItemSerializer):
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
    package_units_count = serializers.DecimalField(source='package_selection.package.units_count', max_digits=12, decimal_places=2, read_only=True)
    package_price = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, allow_null=True)

    class Meta(SaleItemSerializer.Meta):
        fields = SaleItemSerializer.Meta.fields + (
            'package', 'package_id', 'package_name', 'package_quantity', 'package_units_count', 'package_price'
        )
        extra_kwargs = {
            **SaleItemSerializer.Meta.extra_kwargs,
            'quantity': {'required': False},
        }

    def validate(self, attrs):
        package = attrs.get('package')
        package_quantity = attrs.get('package_quantity')
        package_price = attrs.get('package_price')

        attrs = super().validate(attrs)

        if package:
            if package.product_id != attrs['product'].id:
                raise serializers.ValidationError({
                    'package': 'Выбранная упаковка не принадлежит товару.'
                })
            if package_quantity is None or package_quantity <= 0:
                raise serializers.ValidationError({
                    'package_quantity': 'Количество упаковок должно быть больше нуля.'
                })
            if package_price is not None and package_price <= 0:
                raise serializers.ValidationError({
                    'package_price': 'Цена упаковки должна быть больше нуля.'
                })
            attrs['quantity'] = package.units_count * package_quantity

        return attrs

    def to_representation(self, instance):
        data = super().to_representation(instance)
        selection = getattr(instance, 'package_selection', None)
        if selection:
            data['package_quantity'] = f'{selection.package_quantity:.2f}'
            data['package_price'] = f'{(instance.price * selection.package.units_count):.2f}'
        return data


class SaleSerializer(serializers.ModelSerializer):
    """Serializer for sale model."""
    items = PackageAwareSaleItemSerializer(many=True, read_only=False, required=False)
    # Склад, клиент и агент — только свои: без сужения продажа компании A
    # списывала остатки со склада компании B и висела на её клиенте.
    warehouse = CompanyScopedPrimaryKeyRelatedField(
        queryset=Warehouse.objects.all(),
        required=False,
        allow_null=True,
    )
    customer = CompanyScopedPrimaryKeyRelatedField(
        queryset=Customer.objects.all(),
        required=False,
        allow_null=True,
    )
    assigned_agent = CompanyScopedPrimaryKeyRelatedField(
        queryset=User.objects.all(),
        required=False,
        allow_null=True,
    )
    customer_name = serializers.SerializerMethodField()
    customer_phone = serializers.SerializerMethodField()
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    sale_type_display = serializers.CharField(source='get_sale_type_display', read_only=True)
    price_type_display = serializers.CharField(source='get_price_type_display', read_only=True)
    delivery_responsible_type_display = serializers.CharField(source='get_delivery_responsible_type_display', read_only=True)
    assigned_agent_name = serializers.CharField(source='assigned_agent.get_full_name', read_only=True)
    assigned_driver_name = serializers.CharField(source='assigned_driver.get_full_name', read_only=True)
    delivery_status_display = serializers.CharField(source='get_delivery_status_display', read_only=True)
    delivery_confirmed_by_name = serializers.CharField(source='delivery_confirmed_by.get_full_name', read_only=True)
    unloaded_by_name = serializers.CharField(source='unloaded_by.get_full_name', read_only=True)
    payment_marked_by_name = serializers.CharField(source='payment_marked_by.get_full_name', read_only=True)
    payment_reviewed_by_name = serializers.CharField(source='payment_reviewed_by.get_full_name', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    cashier_name = serializers.CharField(source='cashier.get_full_name', read_only=True)
    payment_type_display = serializers.CharField(source='get_payment_type_display', read_only=True)
    change_due = serializers.ReadOnlyField()
    submitted_to_admin_at = serializers.DateTimeField(read_only=True)
    balance = serializers.ReadOnlyField()
    subtotal = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    expenses_total = serializers.ReadOnlyField()
    net_amount = serializers.ReadOnlyField()

    class Meta:
        model = Sale
        fields = (
            'id', 'number', 'date', 'company', 'customer', 'customer_name',
            'customer_phone', 'retail_customer_name', 'retail_customer_phone',
            'warehouse', 'warehouse_name', 'status', 'status_display',
            'sale_type', 'sale_type_display',
            'payment_type', 'payment_type_display', 'cash_received', 'change_due',
            'on_credit', 'price_type', 'price_type_display',
            'delivery_responsible_type', 'delivery_responsible_type_display',
            'assigned_agent', 'assigned_agent_name', 'assigned_driver',
            'assigned_driver_name',
            'delivery_status', 'delivery_status_display', 'delivered_at',
            'delivery_checked_at', 'delivery_confirmed_by',
            'delivery_confirmed_by_name', 'delivery_note',
            'unloaded_at', 'unloaded_by', 'unloaded_by_name',
            'payment_marked_at', 'payment_marked_amount', 'payment_marked_by', 'payment_marked_by_name',
            'payment_reviewed_at', 'payment_reviewed_by', 'payment_reviewed_by_name',
            'payment_rejection_note',
            'subtotal', 'discount_amount',
            'total_amount', 'paid_amount', 'balance', 'expenses_total',
            'net_amount', 'note',
            'created_at', 'updated_at', 'submitted_to_admin_at', 'created_by', 'created_by_name',
            'cashier', 'cashier_name', 'items'
        )
        read_only_fields = (
            'id', 'number', 'status', 'delivery_status', 'delivered_at',
            'delivery_checked_at', 'delivery_confirmed_by',
            'delivery_note', 'unloaded_at', 'unloaded_by',
            'assigned_driver',
            'payment_marked_at', 'payment_marked_amount', 'payment_marked_by',
            'payment_reviewed_at', 'payment_reviewed_by',
            'payment_rejection_note', 'total_amount', 'paid_amount',
            'created_at', 'updated_at', 'submitted_to_admin_at', 'created_by', 'company',
            'cashier'
        )
    def get_customer_name(self, obj):
        if obj.customer:
            return obj.customer.name
        return obj.retail_customer_name or ''

    def get_customer_phone(self, obj):
        if obj.customer:
            return obj.customer.phone
        return obj.retail_customer_phone or ''

    def validate_assigned_agent(self, value):
        if value and value.role != 'agent':
            raise serializers.ValidationError('У выбранного пользователя должна быть роль agent.')
        return value

    def validate(self, attrs):
        request = self.context.get('request')
        is_manager = bool(request and request.user.role in {'super_admin', 'company_admin', 'manager'})
        is_agent = bool(request and request.user.role == 'agent')
        delivery_type = attrs.get('delivery_responsible_type', getattr(self.instance, 'delivery_responsible_type', 'agent'))
        sale_type = attrs.get('sale_type', getattr(self.instance, 'sale_type', 'wholesale'))
        assigned_agent = attrs.get('assigned_agent', getattr(self.instance, 'assigned_agent', None))
        customer = attrs.get('customer', getattr(self.instance, 'customer', None))
        warehouse = attrs.get('warehouse', getattr(self.instance, 'warehouse', None))
        items_data = attrs.get('items')

        if not warehouse:
            if request and hasattr(request.user, 'company') and request.user.company:
                from warehouses.models import Warehouse
                company_wh = Warehouse.objects.filter(company=request.user.company, is_active=True).first()
                if not company_wh:
                    company_wh = Warehouse.objects.create(name="Основной склад", company=request.user.company, created_by=request.user)
                warehouse = company_wh
                attrs['warehouse'] = warehouse
            elif not getattr(self.instance, 'warehouse_id', None):
                raise serializers.ValidationError({'warehouse': 'Не найден склад компании.'})

        payment_type = attrs.get('payment_type', getattr(self.instance, 'payment_type', 'cash'))
        cash_received = attrs.get('cash_received', getattr(self.instance, 'cash_received', None))

        if request and getattr(request.user, 'is_cashier', False):
            if payment_type not in Sale.CASHIER_PAYMENT_TYPES:
                raise serializers.ValidationError({
                    'payment_type': 'На кассе доступны наличные, карта и перевод.'
                })

        if cash_received is not None:
            if payment_type != 'cash':
                # Сдача бывает только с наличных: по карте и переводу приходит
                # ровно сумма чека.
                raise serializers.ValidationError({
                    'cash_received': 'Полученная сумма указывается только при оплате наличными.'
                })
            if cash_received <= 0:
                raise serializers.ValidationError({
                    'cash_received': 'Полученная сумма должна быть больше нуля.'
                })

        if sale_type == 'retail':
            attrs['customer'] = None
            attrs['on_credit'] = False
            attrs['delivery_responsible_type'] = 'pickup'
            attrs['assigned_agent'] = None
            retail_name = str(
                attrs.get('retail_customer_name', getattr(self.instance, 'retail_customer_name', '')) or ''
            ).strip()
            if not retail_name:
                # У кассы покупатель анонимный — не заставляем кассира выдумывать имя.
                if request and getattr(request.user, 'is_cashier', False):
                    attrs['retail_customer_name'] = 'Розничный покупатель'
                else:
                    raise serializers.ValidationError({'retail_customer_name': 'Для розничной продажи укажите имя клиента.'})
            if 'assigned_driver' in attrs:
                attrs['assigned_driver'] = None
        elif not customer and request and request.method != 'PATCH':
            raise serializers.ValidationError({'customer': 'Для оптовой продажи выберите клиента или укажите sale_type=retail.'})
        elif sale_type != 'retail':
            attrs['retail_customer_name'] = ''
            attrs['retail_customer_phone'] = ''

        delivery_type = attrs.get('delivery_responsible_type', delivery_type)
        customer = attrs.get('customer', customer)
        assigned_agent = attrs.get('assigned_agent', assigned_agent)

        if delivery_type == 'agent':
            if is_agent and not assigned_agent:
                attrs['assigned_agent'] = request.user
            if not is_agent and not assigned_agent and customer:
                primary_agent = customer.get_primary_agent()
                if primary_agent:
                    attrs['assigned_agent'] = primary_agent
            if not attrs.get('assigned_agent', assigned_agent) and not (is_manager or is_agent):
                raise serializers.ValidationError({'assigned_agent': 'Выберите агента для доставки.'})

        selected_customer = attrs.get('customer', customer)
        selected_agent = attrs.get('assigned_agent', assigned_agent)

        if is_agent:
            if selected_customer and selected_customer.company_id not in get_visible_company_ids_for_user(request.user):
                raise serializers.ValidationError({'customer': 'Клиент принадлежит другой компании.'})
            if selected_customer and not selected_customer.has_agent(request.user):
                raise serializers.ValidationError({'customer': 'Агент может продавать только своим клиентам.'})
            if selected_agent and selected_agent.id != request.user.id:
                raise serializers.ValidationError({'assigned_agent': 'Агент может назначить доставку только на себя.'})

        attrs['price_type'] = resolve_sale_price_type(selected_customer, selected_agent)

        items_total = None
        if items_data is not None:
            validate_sale_stock_availability(warehouse, items_data, instance=self.instance)
            items_total = self._validate_total_fits(items_data)

        self._validate_discount(attrs, items_total)

        return attrs

    def _validate_discount(self, attrs, items_total):
        """Скидка на чек: в деньгах, не отрицательная и не больше суммы позиций."""
        if 'discount_amount' not in attrs:
            return
        discount = attrs['discount_amount'] or Decimal('0.00')
        if discount < 0:
            raise serializers.ValidationError({'discount_amount': 'Скидка не может быть отрицательной.'})
        if items_total is None:
            items_total = self.instance.items_sum() if self.instance else Decimal('0.00')
        if discount > items_total:
            raise serializers.ValidationError({
                'discount_amount': f'Скидка больше суммы чека ({items_total:.2f} сом).'
            })
        attrs['discount_amount'] = discount

    def _validate_total_fits(self, items_data):
        """Сумма чека обязана влезать в DecimalField(max_digits=12).

        Раньше перебор разрядности проходил все проверки, коммитился вместе со
        списанием склада и падал только на сериализации ответа: клиент получал
        500, а строка оставалась в базе и роняла весь список продаж.
        """
        total = Decimal('0.00')
        for item in items_data:
            price = item.get('price')
            if price is None:
                package = item.get('package')
                if package is not None:
                    package_price = item.get('package_price')
                    if package_price is None:
                        package_price = package.get_price_for_type(
                            resolve_sale_price_type()
                        )
                    price = package_price / package.units_count
                else:
                    price = item['product'].get_price_for_type('standard')
            total += Decimal(item['quantity']) * Decimal(price)

        validate_money_fits(total, field='items', label='Сумма продажи')
        return total

    def create(self, validated_data):
        items_data = validated_data.pop('items', [])
        user = self.context['request'].user
        validated_data['created_by'] = user
        # Чек пробивает кассир — фиксируем его в продаже, чтобы выручку можно было
        # свести по кассиру. Клиент это поле не передаёт, оно read-only.
        if user.is_cashier:
            validated_data['cashier'] = user
        validated_data.setdefault('company', get_request_company(self.context.get('request')))
        customer = validated_data.get('customer')
        assigned_agent = validated_data.get('assigned_agent')
        validated_data['price_type'] = resolve_sale_price_type(customer, assigned_agent)

        staged = Sale(sale_type=validated_data.get('sale_type', 'wholesale')).is_staged
        if staged:
            validated_data['status'] = 'draft'

        with transaction.atomic():
            sale = Sale.objects.create(**validated_data)

            for item_data in items_data:
                package = item_data.pop('package', None)
                package_quantity = item_data.pop('package_quantity', None)
                package_price = item_data.pop('package_price', None)
                if item_data.get('price') is None:
                    if package:
                        selected_package_price = package_price if package_price is not None else package.get_price_for_type(sale.price_type)
                        item_data['price'] = selected_package_price / package.units_count
                    else:
                        item_data['price'] = item_data['product'].get_price_for_type(sale.price_type)
                sale_item = SaleItem.objects.create(sale=sale, **item_data)
                if package:
                    SaleItemPackage.objects.create(
                        sale_item=sale_item,
                        package=package,
                        package_quantity=package_quantity,
                    )

            sale.calculate_total()

            # По шагам — остаётся черновиком: товар спишет склад при выгрузке, оплаты ещё нет.
            # Иначе продажа завершается сразу: списываем склад, статус completed.
            if not staged:
                sale.complete_sale(user)
        return sale

    def update(self, instance, validated_data):
        items_data = validated_data.pop('items', None)
        existing_items = {item.id: item for item in instance.items.select_related('product', 'package_selection__package')}

        previous_warehouse = instance.warehouse
        previous_warehouse_id = instance.warehouse_id
        stock_was_written_off = instance.is_stock_written_off
        previous_quantities = {}
        warehouse_is_changing = 'warehouse' in validated_data
        if (items_data is not None or warehouse_is_changing) and stock_was_written_off:
            previous_quantities = instance.item_quantities_by_product()

        with transaction.atomic():
            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()

            new_quantities = previous_quantities if previous_quantities else instance.item_quantities_by_product()
            if items_data is not None:
                instance.items.all().delete()
                new_quantities = {}
                for item_data in items_data:
                    sale_item_id = item_data.pop('id', None)
                    package = item_data.pop('package', None)
                    package_quantity = item_data.pop('package_quantity', None)
                    package_price = item_data.pop('package_price', None)
                    if item_data.get('price') is None:
                        existing_item = existing_items.get(sale_item_id)
                        if existing_item and existing_item.product_id == item_data['product'].id:
                            item_data['price'] = existing_item.price
                        elif package:
                            selected_package_price = package_price if package_price is not None else package.get_price_for_type(instance.price_type)
                            item_data['price'] = selected_package_price / package.units_count
                        else:
                            item_data['price'] = item_data['product'].get_price_for_type(instance.price_type)
                    sale_item = SaleItem.objects.create(sale=instance, **item_data)
                    new_quantities[sale_item.product_id] = (
                        new_quantities.get(sale_item.product_id, Decimal('0.00')) + sale_item.quantity
                    )
                    if package:
                        SaleItemPackage.objects.create(
                            sale_item=sale_item,
                            package=package,
                            package_quantity=package_quantity,
                        )

                if stock_was_written_off:
                    self._sync_written_off_stock(
                        instance=instance,
                        previous_warehouse=previous_warehouse,
                        previous_warehouse_id=previous_warehouse_id,
                        previous_quantities=previous_quantities,
                        new_quantities=new_quantities,
                    )
            if items_data is not None or 'discount_amount' in validated_data:
                instance.calculate_total()

        return instance

    def _sync_written_off_stock(
        self,
        *,
        instance,
        previous_warehouse,
        previous_warehouse_id,
        previous_quantities,
        new_quantities,
    ):
        request = self.context.get('request')
        user = request.user if request else None

        if instance.warehouse_id != previous_warehouse_id:
            for product_id, quantity in previous_quantities.items():
                stock, _ = Stock.objects.select_for_update().get_or_create(
                    product_id=product_id,
                    warehouse=previous_warehouse,
                )
                stock.quantity += quantity
                stock.save(update_fields=['quantity', 'updated_at'])
                StockMovement.objects.create(
                    product_id=product_id,
                    warehouse=previous_warehouse,
                    movement_type='in',
                    quantity=quantity,
                    reference_type='sale_update',
                    reference_id=instance.id,
                    note=f'Возврат товара при смене склада продажи {instance.number}',
                    created_by=user,
                )

            for product_id, quantity in new_quantities.items():
                stock = Stock.objects.select_for_update().get(
                    product_id=product_id,
                    warehouse=instance.warehouse,
                )
                stock.quantity -= quantity
                stock.save(update_fields=['quantity', 'updated_at'])
                StockMovement.objects.create(
                    product_id=product_id,
                    warehouse=instance.warehouse,
                    movement_type='out',
                    quantity=quantity,
                    reference_type='sale_update',
                    reference_id=instance.id,
                    note=f'Списание товара при смене склада продажи {instance.number}',
                    created_by=user,
                )
            return

        for product_id in set(previous_quantities) | set(new_quantities):
            delta = new_quantities.get(product_id, Decimal('0.00')) - previous_quantities.get(product_id, Decimal('0.00'))
            if delta == 0:
                continue

            stock, _ = Stock.objects.select_for_update().get_or_create(
                product_id=product_id,
                warehouse=instance.warehouse,
            )
            if delta > 0:
                stock.quantity -= delta
                movement_type = 'out'
                movement_quantity = delta
            else:
                stock.quantity += abs(delta)
                movement_type = 'in'
                movement_quantity = abs(delta)
            stock.save(update_fields=['quantity', 'updated_at'])

            StockMovement.objects.create(
                product_id=product_id,
                warehouse=instance.warehouse,
                movement_type=movement_type,
                quantity=movement_quantity,
                reference_type='sale_update',
                reference_id=instance.id,
                note=f'Корректировка позиций продажи {instance.number}',
                created_by=user,
            )


class SaleStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=Sale.STATUS_CHOICES)


class SaleListSerializer(serializers.ModelSerializer):
    """Simplified serializer for sale list."""
    customer_name = serializers.SerializerMethodField()
    customer_phone = serializers.SerializerMethodField()
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    sale_type_display = serializers.CharField(source='get_sale_type_display', read_only=True)
    price_type_display = serializers.CharField(source='get_price_type_display', read_only=True)
    delivery_responsible_type_display = serializers.CharField(source='get_delivery_responsible_type_display', read_only=True)
    assigned_agent_name = serializers.CharField(source='assigned_agent.get_full_name', read_only=True)
    delivery_status_display = serializers.CharField(source='get_delivery_status_display', read_only=True)
    unloaded_by_name = serializers.CharField(source='unloaded_by.get_full_name', read_only=True)
    payment_marked_by_name = serializers.CharField(source='payment_marked_by.get_full_name', read_only=True)
    payment_reviewed_by_name = serializers.CharField(source='payment_reviewed_by.get_full_name', read_only=True)
    cashier_name = serializers.CharField(source='cashier.get_full_name', read_only=True)
    payment_type_display = serializers.CharField(source='get_payment_type_display', read_only=True)
    change_due = serializers.ReadOnlyField()
    submitted_to_admin_at = serializers.DateTimeField(read_only=True)
    balance = serializers.ReadOnlyField()
    subtotal = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    expenses_total = serializers.ReadOnlyField()
    net_amount = serializers.ReadOnlyField()
    items = PackageAwareSaleItemSerializer(many=True, read_only=True)

    class Meta:
        model = Sale
        fields = (
            'id', 'number', 'date', 'customer_name', 'customer_phone', 'warehouse_name', 'status', 'status_display',
            'sale_type', 'sale_type_display',
            'payment_type', 'payment_type_display', 'cash_received', 'change_due',
            'on_credit', 'price_type', 'price_type_display',
            'delivery_responsible_type', 'delivery_responsible_type_display',
            'assigned_agent_name', 'delivery_status',
            'delivery_status_display', 'subtotal', 'discount_amount', 'total_amount', 'paid_amount', 'balance',
            'expenses_total', 'net_amount', 'unloaded_at', 'unloaded_by_name',
            'payment_marked_at', 'payment_marked_amount', 'payment_marked_by_name',
            'payment_reviewed_at', 'payment_reviewed_by_name', 'submitted_to_admin_at',
            'cashier', 'cashier_name', 'items'
        )

    def get_customer_name(self, obj):
        if obj.customer:
            return obj.customer.name
        return obj.retail_customer_name or ''

    def get_customer_phone(self, obj):
        if obj.customer:
            return obj.customer.phone
        return obj.retail_customer_phone or ''


class SaleDeliveryStatusSerializer(serializers.Serializer):
    """Serializer for agent delivery status updates."""
    delivery_status = serializers.ChoiceField(choices=('delivered', 'not_delivered'))
    note = serializers.CharField(required=False, allow_blank=True)


class SalePaymentReviewSerializer(serializers.Serializer):
    """Serializer for admin payment review."""
    note = serializers.CharField(required=False, allow_blank=True)


class SaleMarkPaidSerializer(serializers.Serializer):
    """Serializer for payment amount entered by agent/manager."""
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError('Сумма оплаты должна быть больше нуля.')
        return value


class SaleExpenseSerializer(serializers.ModelSerializer):
    """Serializer for sale expenses."""
    sale_number = serializers.CharField(source='sale.number', read_only=True)
    cashbox_name = serializers.CharField(source='cashbox.name', read_only=True)
    category_display = serializers.CharField(source='get_category_display', read_only=True)
    method_display = serializers.CharField(source='get_method_display', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)

    class Meta:
        model = SaleExpense
        fields = (
            'id', 'sale', 'sale_number', 'company', 'cashbox', 'cashbox_name',
            'date', 'category', 'category_display', 'method', 'method_display',
            'amount', 'note', 'created_at', 'updated_at', 'created_by',
            'created_by_name'
        )
        read_only_fields = ('id', 'company', 'created_at', 'updated_at', 'created_by')

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        validated_data['company'] = validated_data['sale'].company
        return super().create(validated_data)


class SaleReturnItemSerializer(serializers.ModelSerializer):
    """Serializer for customer return item."""
    product = CompanyScopedPrimaryKeyRelatedField(queryset=Product.objects.all())
    product_name = serializers.CharField(source='product.name', read_only=True)
    total = serializers.ReadOnlyField()

    class Meta:
        model = SaleReturnItem
        fields = ('id', 'sale_return', 'product', 'product_name', 'quantity', 'price', 'reason', 'total')
        read_only_fields = ('id', 'sale_return')
        extra_kwargs = {
            'price': {'required': False},
        }

    def validate_quantity(self, value):
        if value <= 0:
            raise serializers.ValidationError('Количество должно быть больше нуля.')
        return value

    def validate_price(self, value):
        if value <= 0:
            raise serializers.ValidationError('Цена возврата должна быть больше нуля.')
        return value


class SaleReturnSerializer(serializers.ModelSerializer):
    """Serializer for customer return document."""
    items = SaleReturnItemSerializer(many=True, required=False)
    sale_number = serializers.CharField(source='sale.number', read_only=True)
    customer_name = serializers.SerializerMethodField()
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    supplier_name = serializers.CharField(source='supplier.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    resolution_display = serializers.CharField(source='get_resolution_display', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    confirmed_by_name = serializers.CharField(source='confirmed_by.get_full_name', read_only=True)

    class Meta:
        model = SaleReturn
        fields = (
            'id', 'number', 'date', 'sale', 'sale_number', 'company',
            'customer', 'customer_name', 'warehouse', 'warehouse_name',
            'supplier', 'supplier_name', 'status', 'status_display',
            'resolution', 'resolution_display', 'total_amount', 'note',
            'confirmed_at', 'created_at', 'updated_at', 'created_by',
            'created_by_name', 'confirmed_by', 'confirmed_by_name', 'items'
        )
        read_only_fields = (
            'id', 'number', 'company', 'customer', 'warehouse', 'status',
            'total_amount', 'confirmed_at', 'created_at', 'updated_at',
            'created_by', 'confirmed_by'
        )

    def get_customer_name(self, obj):
        return obj.customer.name if obj.customer else ''

    def validate(self, attrs):
        sale = attrs.get('sale', getattr(self.instance, 'sale', None))
        resolution = attrs.get('resolution', getattr(self.instance, 'resolution', None))
        supplier = attrs.get('supplier', getattr(self.instance, 'supplier', None))
        items_data = attrs.get('items')

        if sale and sale.status not in ('confirmed', 'shipped', 'completed'):
            raise serializers.ValidationError({'sale': 'Возврат можно создать только по подтвержденной продаже.'})

        if self.instance and sale != self.instance.sale:
            raise serializers.ValidationError({'sale': 'Нельзя менять продажу у созданного возврата.'})

        request = self.context.get('request')
        if request and request.user.role == 'agent' and sale and sale.assigned_agent_id != request.user.id:
            raise serializers.ValidationError({'sale': 'Эта продажа не назначена текущему агенту.'})

        if resolution == 'return_to_supplier' and not supplier:
            raise serializers.ValidationError({'supplier': 'Выберите поставщика для возврата поставщику.'})

        if self.instance is None and not items_data:
            raise serializers.ValidationError({'items': 'Добавьте хотя бы один товар в возврат.'})

        if items_data is not None and sale:
            self._validate_return_quantities(sale, items_data)
            self._validate_return_prices(sale, items_data)

        return attrs

    def _validate_return_prices(self, sale, items_data):
        """Возврат нельзя оформить дороже продажи.

        Цена в строке возврата была необязательной и ни с чем не сверялась:
        продажу на 10 сомов возвращали на 9 999 999.99 и выносили кассу.
        """
        sold_prices = {item.product_id: item.price for item in sale.items.all()}
        for item_data in items_data:
            price = item_data.get('price')
            if price is None:
                continue
            sold_price = sold_prices.get(item_data['product'].id)
            if sold_price is None:
                # Товара нет в продаже — это поймает _validate_return_quantities.
                continue
            if price > sold_price:
                raise serializers.ValidationError({
                    'items': f'Цена возврата больше цены продажи. Продано по {sold_price}.'
                })

    def _validate_return_quantities(self, sale, items_data):
        requested_by_product = {}
        for item_data in items_data:
            product = item_data['product']
            requested_by_product[product.id] = requested_by_product.get(product.id, 0) + item_data['quantity']

        sale_quantities = {
            row['product']: row['quantity']
            for row in sale.items.values('product').annotate(quantity=Sum('quantity'))
        }

        confirmed_returns = SaleReturnItem.objects.filter(
            sale_return__sale=sale,
            sale_return__status='confirmed'
        )
        if self.instance:
            confirmed_returns = confirmed_returns.exclude(sale_return=self.instance)

        returned_by_product = {}
        for row in confirmed_returns.values('product').annotate(quantity=Sum('quantity')):
            returned_by_product[row['product']] = row['quantity']

        for product_id, requested_quantity in requested_by_product.items():
            sold_quantity = sale_quantities.get(product_id)
            if sold_quantity is None:
                raise serializers.ValidationError({'items': 'В возврате есть товар, которого нет в продаже.'})

            available_quantity = sold_quantity - returned_by_product.get(product_id, 0)
            if requested_quantity > available_quantity:
                raise serializers.ValidationError({
                    'items': f'Количество возврата больше доступного. Доступно: {available_quantity}.'
                })

    def create(self, validated_data):
        items_data = validated_data.pop('items', [])
        sale = validated_data['sale']
        user = self.context['request'].user
        validated_data['created_by'] = user
        validated_data['company'] = sale.company
        validated_data['customer'] = sale.customer
        validated_data['warehouse'] = sale.warehouse

        sale_return = SaleReturn.objects.create(**validated_data)

        sale_items_by_product = {
            item.product_id: item
            for item in sale.items.all()
        }
        for item_data in items_data:
            if item_data.get('price') is None:
                # По чеку со скидкой возвращаем то, что покупатель реально заплатил.
                item_data['price'] = sale.discounted_price(sale_items_by_product[item_data['product'].id].price)
            SaleReturnItem.objects.create(sale_return=sale_return, **item_data)

        sale_return.calculate_total()
        return sale_return

    def update(self, instance, validated_data):
        if instance.status != 'draft':
            raise serializers.ValidationError('Изменять можно только черновик возврата.')

        items_data = validated_data.pop('items', None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        if items_data is not None:
            instance.items.all().delete()
            sale_items_by_product = {
                item.product_id: item
                for item in instance.sale.items.all()
            }
            for item_data in items_data:
                if item_data.get('price') is None:
                    item_data['price'] = instance.sale.discounted_price(
                        sale_items_by_product[item_data['product'].id].price
                    )
                SaleReturnItem.objects.create(sale_return=instance, **item_data)
            instance.calculate_total()

        return instance


class SaleReturnListSerializer(serializers.ModelSerializer):
    """Simplified serializer for customer return list."""
    sale_number = serializers.CharField(source='sale.number', read_only=True)
    customer_name = serializers.SerializerMethodField()
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    resolution_display = serializers.CharField(source='get_resolution_display', read_only=True)

    class Meta:
        model = SaleReturn
        fields = (
            'id', 'number', 'date', 'sale_number', 'customer_name',
            'status', 'status_display', 'resolution', 'resolution_display',
            'total_amount'
        )

    def get_customer_name(self, obj):
        return obj.customer.name if obj.customer else ''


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


class InvoiceAgentSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    full_name = serializers.CharField(read_only=True)
    first_name = serializers.CharField(read_only=True)
    last_name = serializers.CharField(read_only=True)
    phone = serializers.CharField(read_only=True)
    email = serializers.EmailField(read_only=True)
    inn = serializers.CharField(read_only=True)


class SaleInvoiceItemSerializer(serializers.ModelSerializer):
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
        model = SaleItem
        fields = (
            'id', 'product_id', 'product_name', 'sku', 'barcode',
            'unit', 'unit_display', 'package_name', 'package_quantity',
            'package_units_count', 'package_price', 'quantity', 'price', 'total'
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


class SaleInvoiceSerializer(serializers.ModelSerializer):
    document_type = serializers.SerializerMethodField()
    title = serializers.SerializerMethodField()
    counterparty_label = serializers.SerializerMethodField()
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    company = InvoiceCompanySerializer(read_only=True)
    counterparty = serializers.SerializerMethodField()
    agent = serializers.SerializerMethodField()
    warehouse = InvoiceWarehouseSerializer(read_only=True)
    items = SaleInvoiceItemSerializer(many=True, read_only=True)
    balance = serializers.ReadOnlyField()
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    generated_at = serializers.SerializerMethodField()
    signatures = serializers.SerializerMethodField()

    class Meta:
        model = Sale
        fields = (
            'document_type', 'title', 'id', 'number', 'date',
            'status', 'status_display', 'payment_type', 'on_credit', 'company', 'counterparty_label',
            'counterparty', 'agent', 'warehouse', 'items', 'total_amount',
            'paid_amount', 'balance', 'note', 'created_by_name',
            'created_at', 'generated_at', 'signatures'
        )

    def get_document_type(self, obj):
        return 'sale_delivery'

    def get_title(self, obj):
        return 'Накладная на доставку'

    def get_counterparty_label(self, obj):
        return 'Клиент'

    def get_counterparty(self, obj):
        if obj.customer:
            return InvoiceCounterpartySerializer(obj.customer).data
        if obj.sale_type == 'retail':
            return {
                'id': None,
                'name': obj.retail_customer_name or 'Розничный клиент',
                'legal_name': '',
                'inn': '',
                'contact_person': '',
                'phone': obj.retail_customer_phone or '',
                'email': '',
                'address': '',
            }
        return None

    def get_agent(self, obj):
        if not obj.assigned_agent_id:
            return None

        return InvoiceAgentSerializer(
            {
                'id': obj.assigned_agent.id,
                'full_name': obj.assigned_agent.get_full_name(),
                'first_name': obj.assigned_agent.first_name,
                'last_name': obj.assigned_agent.last_name,
                'phone': obj.assigned_agent.phone,
                'email': obj.assigned_agent.email,
                'inn': '',
            }
        ).data

    def get_generated_at(self, obj):
        return timezone.localtime(timezone.now())

    def get_signatures(self, obj):
        return {
            'released_by': '',
            'received_by': '',
            'agent': '',
        }

