from django.urls import re_path
from .consumers import PrinterConsumer

websocket_urlpatterns = [
    re_path(r'^ws/print/?$', PrinterConsumer.as_asgi()),
]
