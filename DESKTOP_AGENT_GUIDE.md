# Инструкция для разработчика Десктоп-Агента (Печать чеков через WebSocket)

Данная инструкция описывает подключение локального десктоп-агента к бэкенду по WebSocket для автоматической печати чеков при продажах.

---

## 🔌 Параметры подключения

- **URL подключения**: `ws://<server_host>/ws/print/`
- **Протокол**: WebSocket (`ws://` или `wss://` на продакшене)
- **Авторизация**: JWT Access Token, тремя способами (в порядке предпочтения):
  1. **Подпротокол** `Sec-WebSocket-Protocol: kampa-jwt, <JWT_ACCESS_TOKEN>` — рекомендуемый;
     так подключается веб-интерфейс. Сервер подтверждает подпротокол `kampa-jwt` в ответе.
  2. **Заголовок** `Authorization: Bearer <JWT_ACCESS_TOKEN>` — для серверных клиентов.
  3. **Query-параметр** `?token=<JWT_ACCESS_TOKEN>` — поддерживается для совместимости
     с уже установленными агентами. Не используйте его в новых клиентах: URL сокета
     оседает в логах обратного прокси и в истории соединений вместе с токеном.
- **Адресация**: Каждому авторизованному кассиру автоматически назначается отдельный персональный канал `user_{user_id}`. При пробитии чека этим кассиром сервер отправляет событие печати только на его подключенный десктоп-агент.

---

## 📩 Формат входящих сообщений от сервера

### 1. При успешном подключении (Handshake):
```json
{
  "type": "connection_established",
  "status": "connected",
  "user_id": 15,
  "cashier_name": "Иванов Иван",
  "message": "Успешное подключение к серверу печати чеков."
}
```

### 2. При успешной продаже (Событие печати чека):
```json
{
  "type": "print_receipt",
  "receipt_text": "             МОЯ КОМПАНИЯ            \n================================\nЧек №:                  SL-00105\nДата/Время:     22.07.2026 14:55\nКассир:              Иванов Иван\n--------------------------------\n1. Молоко 3.2% 1Л\n   2 х 85.00 сом       170.00 сом\n2. Хлеб Ташкентский\n   1 х 35.00 сом        35.00 сом\n--------------------------------\nИТОГО к оплате:       205.00 сом\nОплата:                 Наличные\nВнесено:              205.00 сом\n================================\n       СПАСИБО ЗА ПОКУПКУ!      \n         Сохраняйте чек         \n\n\n",
  "sale_data": {
    "sale_id": 105,
    "number": "SL-00105",
    "date": "2026-07-22",
    "created_at": "2026-07-22 14:55:00",
    "company": {
      "id": 1,
      "name": "Моя Компания"
    },
    "cashier": {
      "id": 15,
      "name": "Иванов Иван"
    },
    "customer": "Розничный покупатель",
    "total_amount": 205.0,
    "paid_amount": 205.0,
    "payment_type": "cash",
    "items": [
      {
        "id": 201,
        "product_name": "Молоко 3.2% 1Л",
        "sku": "MLK-01",
        "barcode": "470001234567",
        "quantity": 2.0,
        "price": 85.0,
        "total_amount": 170.0
      }
    ]
  },
  "created_at": "2026-07-22 14:55:00"
}
```

> 💡 **Примечание**: Агент может сразу отправлять `receipt_text` напрямую на чековый термопринтер (или через ESC/POS / системный драйвер), либо брать структурированный `sale_data` и кастомизировать шаблон печати под нужный принтер.

---

## 💻 Пример десктоп-клиента на Python

```python
import time
import json
import websocket # pip install websocket-client

SERVER_WS_URL = "ws://localhost:8000/ws/print/"
JWT_TOKEN = "ВАШ_ACCESS_TOKEN_КАССИРА"

def send_to_local_printer(receipt_text):
    """
    Отправка текста на локальный принтер (например, через win32print, escpos или СОМ-порт)
    """
    print("\n========= ПЕЧАТЬ ЧЕКА =========")
    print(receipt_text)
    print("===============================\n")

def on_message(ws, message):
    data = json.loads(message)
    msg_type = data.get("type")
    
    if msg_type == "connection_established":
        print(f"✅ Подключено! Кассир: {data.get('cashier_name')}")
    elif msg_type == "print_receipt":
        receipt_text = data.get("receipt_text")
        print(f"🧾 Получен чек для печати #{data.get('sale_data', {}).get('number')}")
        send_to_local_printer(receipt_text)

def on_error(ws, error):
    print(f"❌ Ошибка WebSocket: {error}")

def on_close(ws, close_status_code, close_msg):
    print(f"⚠️ Соединение закрыто ({close_status_code}: {close_msg}). Переподключение через 5 сек...")
    time.sleep(5)
    connect()

def connect():
    url = f"{SERVER_WS_URL}?token={JWT_TOKEN}"
    ws = websocket.WebSocketApp(
        url,
        on_message=on_message,
        on_error=on_error,
        on_close=on_close
    )
    ws.run_forever()

if __name__ == "__main__":
    connect()
```

---

## 💻 Пример десктоп-клиента на JavaScript (Node.js / Electron)

```javascript
const WebSocket = require('ws');

const SERVER_WS_URL = 'ws://localhost:8000/ws/print/';
const JWT_TOKEN = 'ВАШ_ACCESS_TOKEN_КАССИРА';

function connect() {
  const url = `${SERVER_WS_URL}?token=${JWT_TOKEN}`;
  const ws = new WebSocket(url);

  ws.on('open', () => {
    console.log('🔗 Соединение с сервером печати установлено');
  });

  ws.on('message', (data) => {
    try {
      const payload = JSON.parse(data);
      if (payload.type === 'connection_established') {
        console.log(`✅ Авторизован кассир: ${payload.cashier_name}`);
      } else if (payload.type === 'print_receipt') {
        console.log('🧾 Отправка чека на принтер:');
        console.log(payload.receipt_text);
        // Здесь вызов локальной функции печати: printThermalReceipt(payload.receipt_text);
      }
    } catch (err) {
      console.error('Ошибка обработки сообщения:', err);
    }
  });

  ws.on('close', (code, reason) => {
    console.log(`⚠️ Отключено (${code}). Повтор через 5 секунд...`);
    setTimeout(connect, 5000);
  });

  ws.on('error', (err) => {
    console.error('❌ Ошибка WebSocket:', err.message);
  });
}

connect();
```
