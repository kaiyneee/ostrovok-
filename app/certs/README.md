# CA для GigaChat

`russian_trusted_root_ca.pem` скачан 29 октября 2026 с официального адреса, указанного в [документации Сбера](https://developers.sber.ru/docs/ru/gigachat/certificates):

https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt

SHA-256 fingerprint сертификата: `D2:6D:2D:02:31:B7:C3:9F:92:CC:73:85:12:BA:54:10:35:19:E4:40:5D:68:B5:BD:70:3E:97:88:CA:8E:CF:31`.

Он добавляется только в TLS-контекст клиента GigaChat вместе со стандартными корневыми сертификатами. Проверка TLS включена; системное хранилище доверия не изменяется. При необходимости другой актуальный CA можно указать через `GIGACHAT_CA_BUNDLE_FILE`.
