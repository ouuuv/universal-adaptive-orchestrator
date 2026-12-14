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
| 400 عند إنشاء مستخدم | `clearance` غير صالح، أو `sites` ليست قائمة، أو قاعدة سياق/وقت غير صالحة |

## قواعد السياق والوقت (ADR-0028)
سمات اختيارية على المستخدم/الخدمة، **تقييدية فقط**، تُطبَّق عند المصادقة على كل مسار HTTP:
- `not_before` / `not_after`: لحظة ISO-8601 مع إزاحة إلزامية (`Z` أو `+03:00`). تسري على المدير أيضاً.
- `access_windows`: قائمة `{"days":["sun",...],"start":"HH:MM","end":"HH:MM","tz":"Asia/Riyadh"}`. النهاية غير
  شاملة، و`24:00` مسموح. إذا كانت `start > end` فالنافذة تعبر منتصف الليل وتُحسب ليوم بدايتها.
- `source_networks`: قائمة CIDR. يُستخدم عنوان المقبس (socket peer) فقط، ولا يُوثق بـ `X-Forwarded-For`.

```bash
# مشغل وردية صباحية من شبكة المصنع فقط، صالح حتى نهاية العقد
curl -X POST -H "Authorization: Bearer $ADMIN" -H 'content-type: application/json' \
  -d '{"tenant_id":"acme","name":"op-shift","roles":["operator"],"attrs":{"not_after":"2027-06-30T00:00:00+03:00",
       "access_windows":[{"days":["sun","mon","tue","wed","thu"],"start":"06:00","end":"14:00","tz":"Asia/Riyadh"}],
       "source_networks":["10.20.0.0/16"]}}' \
  http://127.0.0.1:8100/v1/admin/principals
```

| العرض | السبب |
|---|---|
| 403 و`detail.reason=outside_access_window` | الطلب خارج النوافذ (تحقق من `tz` وساعة الخادم/NTP) |
| 403 و`expired` / `not_yet_valid` | خارج فترة الصلاحية |
| 403 و`source_network_not_allowed` / `source_network_unknown` | عنوان العميل خارج الشبكات، أو أن الطلب يمر عبر وكيل عكسي (العنوان هو عنوان الوكيل) |
| 403 و`invalid_access_context` | قاعدة مخزنة تالفة: الرفض هو السلوك الآمن، فأعد إنشاء المستخدم |

يُسجَّل كل رفض في سجل التدقيق باسم `auth.context_denied`، مرة واحدة كل 60 ثانية لكل مستخدم وسبب ولكل نسخة.
لا توجد واجهة لتعديل السمات بعد الإنشاء: أبطِل المستخدم (revoke) وأنشئه من جديد.

## حدود
القرار يُتخذ لكل طلب عند المصادقة. سير العمل الذي أُرسل داخل النافذة يستمر بعد انتهائها، والمرفوض هو الطلبات الجديدة فقط.
لا توجد بعد قائمة وكلاء موثوقين، ولا تُستهلك ادعاءات IdP خارجي (عائق خارجي مسجل).
عزل المواقع على القوائم والتفاصيل مطبّق وفق ADR-0025/0026 (انظر `TEST_EVIDENCE/phase3/abac-site-scope-consistency`).
