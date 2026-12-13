# دليل تشغيل: مستوى التحكم (نسخ متعددة)

النطاق: `uao server` (ADR-0006/0007). الحالة: مُختبر على مضيف واحد بعمليات منفصلة على SQLite وPostgreSQL 16؛ **التشغيل على عدة مضيفات لم يُختبر بعد**.

## التشغيل
```bash
pip install -e '.[postgres]'
export UAO_STORE_URL='postgresql://uao@db.internal:5432/uao?sslmode=verify-full'   # مثال؛ لا تضع كلمات سر في الأوامر
export UAO_BOOTSTRAP_TOKEN_FILE=/var/lib/uao/admin.tok      # يُكتب مرة واحدة بصلاحية 0600
uao dist --store "$UAO_STORE_URL" migrate                   # آمن مع عدة نسخ (advisory lock)
uao server --store "$UAO_STORE_URL" --port 8080 --replica-id cp-a
uao server --store "$UAO_STORE_URL" --port 8080 --replica-id cp-b   # على مضيف آخر
```
المتغيرات: `UAO_PARTITIONS` (افتراضي 16، ثابت بعد الإنشاء)، `UAO_PARTITION_TTL`، `UAO_LEASE_TTL`، `UAO_NODE_TTL`، `UAO_TICK_INTERVAL`، `UAO_MAX_QUEUE_DEPTH`، `UAO_PG_IDLE_TX_TIMEOUT_MS`، `UAO_PG_LOCK_TIMEOUT_MS`.
TLS: إما `--ssl-certfile/--ssl-keyfile` أو بروكسي عكسي؛ لم يُختبر بين مضيفات.

## الصحة والملكية
```bash
curl -s http://cp-a:8080/v1/ready            # owned_partitions لهذه النسخة
uao dist --server http://cp-a:8080 --token-file admin.tok cluster   # كل الأقسام: owner/epoch/lease
curl -s -H "Authorization: Bearer $(cat admin.tok)" http://cp-a:8080/v1/metrics
```
توقع: كل قسم له مالك واحد؛ التوزيع ≈ `ceil(P / عدد النسخ الحية)`.

## حادث: سقوط نسخة أو تجمدها
1. لا إجراء يدوي مطلوب: بعد `UAO_PARTITION_TTL` تستحوذ نسخة حية على الأقسام مع `epoch+1`.
2. تحقّق: `uao dist ... cluster` — لا قسم بلا مالك لأكثر من TTL + tick.
3. إن عادت النسخة المتجمدة فسترفض كتابتها (`Fenced`) وتظهر في سجلها رسالة `lost partition ...: fenced|renew failed`. هذا سلوك صحيح.
4. ما ليس مضموناً: رسالة outbox قد تُرسَل مرتين (at-least-once)؛ المستهلكون يزيلون التكرار بـ`X-UAO-Message-Id`.

## حادث: قاعدة البيانات غير متاحة
النسخ تفقد التجديد فتتوقف عن التنسيق (لا كتابة بلا fencing)، والعمال يطبقون `offline_policy`. بعد العودة تُستعاد الملكية تلقائياً. اختبار فشل قاعدة البيانات **لم يُنفّذ بعد** (المرحلة 3).

## التدقيق
```bash
uao dist --server URL --token-file admin.tok audit verify    # {"ok": true, ...} أو broken_at_seq
```
