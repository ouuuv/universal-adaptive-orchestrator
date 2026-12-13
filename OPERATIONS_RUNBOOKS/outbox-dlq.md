# دليل تشغيل: Outbox وDead-Letter

- الإعداد: `UAO_OUTBOX_WEBHOOKS=https://sink.example/hook` (يخضع لفحص egress؛ للعناوين الداخلية أضف `UAO_EGRESS_ALLOWLIST=host:port`)، `UAO_OUTBOX_MAX_ATTEMPTS` (8).
- الضمان: at-least-once مع ترتيب لكل `ordering_key` (معرّف سير العمل). يجب على المستقبل إزالة التكرار بـ`X-UAO-Message-Id`.
- فحص الرسائل الميتة وإعادة تشغيلها بعد إصلاح المستقبل:
  ```bash
  uao dist ... dlq list
  uao dist ... dlq replay <id>
  ```
- رسالة في DLQ لا تحجب ما بعدها من نفس المفتاح؛ إعادة التشغيل قد توصلها بعد رسائل أحدث — المستقبل يجب أن يتحمل ذلك (استخدم `seq`).
