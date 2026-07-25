# Документация для фронтенда: Панель SuperAdmin (Управление компаниями, аналитика и ошибки)

Все эндпоинты в этом документе доступны **только пользователям с ролью `super_admin`** (Владелец сервиса KAMPA). В заголовке каждого запроса необходимо передавать `Authorization: Bearer <token>`.

---

## 1. Сводка и список компаний

### 1.1 Получить общую статистику по всем клиентам
Используется для шапки панели владельца сервиса.

```http
GET /api/v1/tenants/summary/
```

**Пример ответа:**
```json
{
  "companies_total": 12,
  "companies_active": 10,
  "companies_blocked": 2
}
```

---

### 1.2 Получить список компаний-клиентов
Поддерживает пагинацию, поиск и фильтрацию.

```http
GET /api/v1/tenants/?search=ОсОО&is_active=true&ordering=-created_at&page=1
```

**Параметры запроса (Query Params):**
* `search` (строка) — поиск по названию, юр. названию, ИНН, телефону, email.
* `is_active` (`true` | `false`) — фильтр по статусу активности компании.
* `ordering` (строка) — сортировка (`name`, `-name`, `created_at`, `-created_at`).
* `page` (число) — номер страницы (по умолчанию 1, пагинация по 20 элементов).

**Пример ответа:**
```json
{
  "count": 1,
  "next": null,
  "previous": null,
  "results": [
    {
      "id": 5,
      "name": "ОсОО Торговый Дом",
      "legal_name": "ОсОО Торговый Дом Бишкек",
      "inn": "12345678901234",
      "phone": "+996555123456",
      "email": "info@td.kg",
      "address": "г. Бишкек, ул. Киевская 10",
      "website": "https://td.kg",
      "description": "Сеть оптовых складов",
      "support_notes": "Клиент просит настроить интеграцию с термопринтером чеков.",
      "is_active": true,
      "created_at": "2026-07-22T12:00:00Z",
      "staff_count": 8,
      "products_count": 1420,
      "sales_count": 350,
      "revenue": "1250000.00",
      "last_sale_at": "2026-07-22T20:15:00Z",
      "owner": {
        "id": 12,
        "full_name": "Асан Усенов",
        "email": "owner@td.kg",
        "phone": "+996555123456"
      }
    }
  ]
}
```

---

## 2. Создание, блокировка и заметки компании

### 2.1 Завести новую компанию вместе с её владельцем
Создает компанию и первого администратора (`owner`) в одной транзакции.

```http
POST /api/v1/tenants/
```

**Тело запроса (JSON):**
```json
{
  "name": "ОсОО Азия Трейд",
  "legal_name": "ОсОО Азия Трейд Групп",
  "inn": "98765432109876",
  "phone": "+996700112233",
  "email": "contact@asiatrade.kg",
  "address": "г. Бишкек, ул. Чуй 45",
  "support_notes": "Первичный контакт: Азамат",
  "owner_email": "admin@asiatrade.kg",
  "owner_first_name": "Азамат",
  "owner_last_name": "Бакиров",
  "owner_phone": "+996700112233",
  "owner_password": "SecurePassword123!"
}
```

---

### 2.2 Блокировка компании (Приостановка доступа)
Все сотрудники компании немедленно теряют доступ к системе.

```http
POST /api/v1/tenants/{id}/block/
```

---

### 2.3 Разблокировка компании
Возвращает доступ всем сотрудникам компании.

```http
POST /api/v1/tenants/{id}/unblock/
```

---

### 2.4 Обновить заметки техподдержки по компании
Позволяет SuperAdmin сохранять любые внутренние пометки, договоренности или пароли устройств поддержки.

```http
POST /api/v1/tenants/{id}/update_support_notes/
```

**Тело запроса (JSON):**
```json
{
  "support_notes": "Клиенту выдана скидка до 1 августа. Настроен принтер Xprinter."
}
```

---

## 3. Управление пользователями компании, паролями и вход от их имени

### 3.1 Получить список всех пользователей конкретной компании

```http
GET /api/v1/tenants/{id}/users/
```

**Пример ответа:**
```json
[
  {
    "id": 12,
    "email": "owner@td.kg",
    "first_name": "Асан",
    "last_name": "Усенов",
    "full_name": "Асан Усенов",
    "phone": "+996555123456",
    "role": "company_admin",
    "role_display": "Администратор компании",
    "is_active": true,
    "last_login": "2026-07-22T19:30:00Z",
    "date_joined": "2026-07-01T10:00:00Z"
  },
  {
    "id": 15,
    "email": "cashier1@td.kg",
    "first_name": "Айгуль",
    "last_name": "Бектеналы",
    "full_name": "Айгуль Бектеналы",
    "phone": "+996700998877",
    "role": "cashier",
    "role_display": "Кассир",
    "is_active": true,
    "last_login": "2026-07-22T18:00:00Z",
    "date_joined": "2026-07-05T09:00:00Z"
  }
]
```

---

### 3.2 Сбросить / Установить новый пароль пользователю компании
SuperAdmin может моментально выдать новый пароль любому сотруднику. Старые токены авторизации этого пользователя автоматически аннулируются.

```http
POST /api/v1/tenants/{id}/reset_user_password/
```

**Тело запроса (JSON):**
```json
{
  "user_id": 15,
  "new_password": "NewTempPassword2026!"
}
```

**Ответ:**
```json
{
  "detail": "Пароль для cashier1@td.kg успешно обновлён.",
  "user": {
    "id": 15,
    "email": "cashier1@td.kg",
    "full_name": "Айгуль Бектеналы",
    "role": "cashier"
  }
}
```

---

### 3.3 Служебный вход под аккаунтом клиента (Impersonation Token)
Позволяет SuperAdmin мгновенно получить JWT-токен любого сотрудника компании и зайти в приложение "его глазами" для оказания поддержки.

```http
POST /api/v1/tenants/{id}/impersonate/
```

**Тело запроса (JSON):**
```json
{
  "user_id": 15
}
```

**Ответ:**
```json
{
  "access": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
  "refresh": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
  "user": {
    "id": 15,
    "email": "cashier1@td.kg",
    "full_name": "Айгуль Бектеналы",
    "role": "cashier"
  },
  "detail": "Сгенерирован токен авторизации для входа под пользователем cashier1@td.kg"
}
```

---

## 4. Детальная аналитика компании

### 4.1 Получить аналитический отчет по компании

```http
GET /api/v1/tenants/{id}/analytics/
```

**Пример ответа:**
```json
{
  "company_id": 5,
  "company_name": "ОсОО Торговый Дом",
  "revenue_total": "1250000.00",
  "sales_count": 350,
  "sales_completed_count": 310,
  "sales_draft_count": 40,
  "products_count": 1420,
  "warehouses_count": 3,
  "staff_count": 8,
  "unresolved_errors_count": 2,
  "recent_sales": [
    {
      "id": 890,
      "number": "S-000350",
      "date": "2026-07-22",
      "total_amount": "4500.00",
      "status": "completed"
    }
  ]
}
```

---

## 5. Мониторинг и центр отслеживания ошибок (`SystemErrorLog`)

Система автоматически фиксирует все неотловленные 500-ошибки и сбои API с привязкой к компании и пользователю.

### 5.1 Получить сводку ошибок для дашборда

```http
GET /api/v1/system-errors/stats/
```

**Ответ:**
```json
{
  "total_errors": 15,
  "unresolved_errors": 3,
  "critical_unresolved": 1
}
```

---

### 5.2 Список всех ошибок в системе

```http
GET /api/v1/system-errors/?company=5&is_resolved=false&level=critical&search=sales
```

**Параметры запроса (Query Params):**
* `company` (ID компании) — фильтр по конкретной компании.
* `is_resolved` (`true` | `false`) — фильтр по статусу решения.
* `level` (`warning` | `error` | `critical`) — уровень критичности.
* `search` (строка) — поиск по URL, тексту ошибки, имени компании или email.

**Пример ответа:**
```json
{
  "count": 1,
  "next": null,
  "previous": null,
  "results": [
    {
      "id": 42,
      "company": 5,
      "company_name": "ОсОО Торговый Дом",
      "user": 15,
      "user_email": "cashier1@td.kg",
      "user_full_name": "Айгуль Бектеналы",
      "level": "error",
      "endpoint": "/api/v1/sales/",
      "method": "POST",
      "message": "KeyError: 'warehouse_id'",
      "traceback": "Traceback (most recent call last):\n  File \"views.py\", line 45...",
      "request_payload": "{\"customer\": 10, \"items\": []}",
      "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)...",
      "ip_address": "217.131.2.14",
      "is_resolved": false,
      "resolution_note": "",
      "resolved_at": null,
      "resolved_by": null,
      "resolved_by_email": null,
      "created_at": "2026-07-22T18:45:12Z"
    }
  ]
}
```

---

### 5.3 Пометить ошибку как "Решено"

```http
POST /api/v1/system-errors/{id}/resolve/
```

**Тело запроса (JSON):**
```json
{
  "resolution_note": "Исправлена передача ID склада во фронтенд-форме кассира."
}
```

---

## 6. Примеры TypeScript типов и вызовов (Axios)

```typescript
// Типы данных
export interface Tenant {
  id: number;
  name: string;
  legal_name: string;
  inn: string;
  phone: string;
  email: string;
  address: string;
  support_notes: string;
  is_active: boolean;
  staff_count: number;
  products_count: number;
  sales_count: number;
  revenue: string;
  last_sale_at: string | null;
  owner: {
    id: number;
    full_name: string;
    email: string;
    phone: string;
  } | null;
}

export interface TenantUser {
  id: number;
  email: string;
  first_name: string;
  last_name: string;
  full_name: string;
  phone: string;
  role: string;
  role_display: string;
  is_active: boolean;
  last_login: string | null;
}

export interface SystemErrorLog {
  id: number;
  company_name: string;
  user_email: string;
  level: 'warning' | 'error' | 'critical';
  endpoint: string;
  method: string;
  message: string;
  traceback: string;
  request_payload: string;
  is_resolved: boolean;
  created_at: string;
}

// Примеры API запросов
import axios from 'axios';

const api = axios.create({
  baseURL: '/api/v1',
});

// 1. Получить список пользователей компании
export const getTenantUsers = async (tenantId: number) => {
  const { data } = await api.get<TenantUser[]>(`/tenants/${tenantId}/users/`);
  return data;
};

// 2. Сбросить пароль сотруднику компании
export const resetUserPassword = async (tenantId: number, userId: number, newPassword: string) => {
  const { data } = await api.post(`/tenants/${tenantId}/reset_user_password/`, {
    user_id: userId,
    new_password: newPassword,
  });
  return data;
};

// 3. Войти от имени клиента
export const impersonateUser = async (tenantId: number, userId: number) => {
  const { data } = await api.post<{ access: string; refresh: string }>(`/tenants/${tenantId}/impersonate/`, {
    user_id: userId,
  });
  // Сохранить новые токены клиента в localStorage/State
  localStorage.setItem('access_token', data.access);
  localStorage.setItem('refresh_token', data.refresh);
  return data;
};

// 4. Пометить ошибку как решенную
export const resolveSystemError = async (errorId: number, note: string) => {
  const { data } = await api.post(`/system-errors/${errorId}/resolve/`, {
    resolution_note: note,
  });
  return data;
};
```
