# دليل تشغيل: ABAC — المواقع والتصنيف والموافقات حسب الموقع

النطاق: ADR-0023. مُختبر في `tests/distributed/test_abac.py` على SQLite وPostgreSQL.

## السمات
- على الكيان: `attrs.classification` ∈ `public|internal|confidential|restricted` (افتراضي `internal`؛ أي قيمة غير
  معروفة تُعامل `restricted`).
- على المستخدم: `attrs.clearance` (افتراضي `internal`)، `attrs.sites` قائمة معرفات كيانات Site أو `["*"]`؛ غيابها = غير مقيد.

```bash
# مشغل مقيد بموقع plant1 بتصريح confidential
curl -X POST -H "Authorization: Bearer $ADMIN" -H 'content-type: application/json' \
  -d '{"tenant_id":"acme","name":"op1","roles":["operator"],"attrs":{"sites":["<site_entity_id>"],"clearance":"confidential"}}' \
  http://127.0.0.1:8100/v1/admin/principals
```

## السلوك المتوقع
- القراءة لكائن غير مسموح تُرجع **404** (وليس 403) كي لا تكشف وجوده؛ الأبناء والعلاقات تُرشّح؛ `impact` يعيد `hidden_by_policy`.
- الكتابة فوق التصريح أو لموقع آخر → 403.
- التصدير ممنوع للمقيدين بموقع ولمن تصريحه أقل من أعلى تصنيف في المستأجر.
- موافقات OT: خطوة على بوابة موسومة `site:plant1` تُوجّه لعقد plant1 فقط، ولا يوافق عليها إلا site_owner/safety_officer
  يشمل `attrs.sites` لديه plant1 (أو غير مقيد).

## تشخيص
| العرض | السبب المرجح |
|---|---|
| مستخدم يرى 404 لكائن موجود | الموقع أو التصنيف خارج سماته — راجع `attrs` |
| 403 على موافقة | المعتمد ليس من نفس موقع الخطوة |
| 400 عند إنشاء مستخدم | `clearance` غير صالح أو `sites` ليست قائمة |

## حدود
لا توجد قواعد زمنية/سياقية أخرى. قوائم المهام/سير العمل/التدقيق معزولة حسب المستأجر فقط وليست حسب الموقع.
