from whitenoise.storage import CompressedManifestStaticFilesStorage


class TolerantManifestStaticFilesStorage(CompressedManifestStaticFilesStorage):
    """Manifest-хранилище, не падающее на битых ссылках внутри чужих файлов.

    drf-yasg 1.21.17 ссылается в redoc.min.js на redoc.min.map, а в пакете лежит
    redoc.min.js.map — штатное хранилище на этом роняет collectstatic, и
    контейнер уходит в бесконечный перезапуск. Битую ссылку оставляем как есть:
    sourcemap нужен только в devtools и на работу сайта не влияет.
    """

    def hashed_name(self, name, content=None, filename=None):
        try:
            return super().hashed_name(name, content, filename)
        except ValueError:
            return name
