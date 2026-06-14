-- Import suppliers from "Поставщики.xlsx".
-- Change these IDs before running:
-- company_id: target company from companies_company
-- created_by_id: user who will be marked as importer, can be NULL

WITH import_settings AS (
    SELECT
        1::bigint AS company_id,
        NULL::bigint AS created_by_id
),
raw_suppliers(name) AS (
    VALUES
        ('Баян сулуу Рустэль'),
        ('М.И. Компани'),
        ('Сибирь Трейд'),
        ('Азия Ширин'),
        ('Арбис'),
        ('Аср Кей Джи конти'),
        ('Ата Демар плюс'),
        ('Бактияр Ош'),
        ('Барбол'),
        ('Гулира Бишкек'),
        ('Дельфин Трейдинг крошка'),
        ('Дея'),
        ('Койчиев'),
        ('Краферс'),
        ('Кундуз Бишкек'),
        ('Нуржамал'),
        ('Ордо Трейд'),
        ('Рошен'),
        ('Ручной бантик.'),
        ('Ташкент'),
        ('Туркменстан'),
        ('Экран Узбекистан')
),
numbered_suppliers AS (
    SELECT
        row_number() OVER () AS row_number,
        trim(name) AS name
    FROM raw_suppliers
    WHERE trim(name) <> ''
)
INSERT INTO counterparties_supplier (
    name,
    legal_name,
    inn,
    contact_person,
    phone,
    email,
    address,
    company_id,
    balance,
    note,
    is_active,
    created_at,
    updated_at,
    created_by_id
)
SELECT
    s.name,
    '',
    '',
    s.name,
    '+996701' || lpad(s.row_number::text, 6, '0'),
    '',
    'Тестовый адрес',
    i.company_id,
    0.00,
    'Импорт из Excel: Поставщики.xlsx',
    TRUE,
    NOW(),
    NOW(),
    i.created_by_id
FROM numbered_suppliers s
CROSS JOIN import_settings i
WHERE NOT EXISTS (
    SELECT 1
    FROM counterparties_supplier existing
    WHERE existing.company_id = i.company_id
      AND lower(trim(existing.name)) = lower(s.name)
);
