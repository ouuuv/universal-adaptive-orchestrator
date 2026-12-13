# دليل تشغيل: نموذج المؤسسة/المصنع وطبقة المعرفة

النطاق: `/v1/domain/*` و`uao dist entity|link|fact|domain-export|domain-import` (ADR-0017). مُختبر في
`tests/distributed/test_domain_inproc.py` و`test_scenarios.py` على SQLite وPostgreSQL.

## عرض المخطط
```bash
uao dist --server URL --token-file admin.tok entity list --type Machine --tenant acme
curl -H "Authorization: Bearer $TOK" "URL/v1/domain/schema"
```
المدير العام (tenant `*`) يجب أن يمرر `--tenant` / `tenant_id`؛ مبادئ المستأجر لا تحتاج ذلك.

## إنشاء/تحديث كيان
ملف JSON: `{"tenant_id":"acme","type":"Machine","key":"L1-M1","name":"…","parent":"Line:L1","attrs":{"criticality":"high"}}`
```bash
uao dist ... entity upsert machine.json
uao dist ... entity transition Machine:L1-M1 --state MAINTENANCE --reason "bearing" --tenant acme
uao dist ... entity history Machine:L1-M1 --tenant acme     # كل نسخة محفوظة
uao dist ... entity impact Line:L1 --tenant acme            # ما الذي يتأثر إن توقف الخط
uao dist ... entity archive Supplier:old --reason "contract ended" --tenant acme   # لا حذف أبداً
```
- تغيير `attrs.state` بالكتابة المباشرة مرفوض؛ استخدم `transition` (آلة الحالات).
- تعارض النسخ: مرّر `if_version`؛ عند `409` أعد القراءة ثم أعد المحاولة.

## الحقائق والمصدر والثقة
```bash
uao dist ... fact Machine:L1-M1 vibration 4.2 --source ot:gw-plant1 --trust internal --tenant acme
uao dist ... entity facts Machine:L1-M1 --predicate vibration --tenant acme
```
- `verified` لا يسجلها إلا `admin` أو `steward`.
- حقيقة أقدم أو أقل ثقة لا تحل محل الحالية؛ تُحفظ في التاريخ (`history_late` / `history_lower_trust`).

## نسخ واستيراد نموذج مستأجر
```bash
uao dist ... domain-export acme-domain.json --tenant acme
uao dist ... domain-import acme-domain.json --tenant acme   # كل شيء أو لا شيء
```

## أعطال شائعة
| العرض | السبب | الإجراء |
|---|---|---|
| `403 tenant not accessible` | مدير عام بلا `tenant_id` | أضف `--tenant` |
| `DOMAIN_CONFLICT budget exceeded` في خطوة | الميزانية غير كافية | راجع `Budget` ثم أعد الإرسال؛ لا كتابات جزئية (savepoint) |
| `dependency cycle` | علاقة `depends_on`/`reports_to` تنشئ حلقة | صحّح التصميم؛ الحلقات ممنوعة |
