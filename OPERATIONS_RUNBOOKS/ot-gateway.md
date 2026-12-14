# دليل تشغيل: بوابة OT والحوادث في المصنع

النطاق: `uao ot-gateway` (ADR-0011، ADR-0019). مُختبر على **المحاكي فقط** (`tests/distributed/test_ot_gateway.py`،
`test_scenarios.py`). لم يُختبر مع PLC حقيقي أو شبكة OT DMZ.

> UAO ليس نظام تحكم آني ولا نظام سلامة. لا يمكنه الضغط على E-stop ولا إطلاقه ولا تجاوز أي interlock. إيقاف
> الطوارئ وإعادة الضبط تتم **محلياً على الآلة** فقط.

## تشغيل البوابة
```bash
# الرموز تُخزن كبصمة SHA-256 فقط
python -c 'import hashlib,sys;print(hashlib.sha256(sys.argv[1].encode()).hexdigest())' "$UAO_OT_GATEWAY_TOKEN"
uao ot-gateway --config gw.yaml --check-config      # يرفض الإعداد غير الآمن برمز خروج 2
uao ot-gateway --config gw.yaml --host 10.20.0.5 --port 8200
```
مثال `gw.yaml` (افتراضي `mode: read-only`):
```yaml
gateway_id: gw-plant1
site: plant1
mode: read-only            # advisory-write يجب تفعيله صراحة
clients:
  - {name: uao, token_sha256: "<64 hex>", scopes: [read]}
  - {name: auditor, token_sha256: "<64 hex>", scopes: [audit]}
read_allowlist: ["L1.*.temperature", "L1.*.speed_rpm", "L1.*.state"]
audit_path: /var/lib/uao-ot/audit.jsonl
backend: {type: simulator, lines: {L1: [M1, M2]}}
```
للكتابة الاستشارية: `mode: advisory-write` و`write_allowlist: [{tag: L1.M1.speed_setpoint, min: 100, max: 1200, max_step: 300}]`،
`min_write_interval_seconds` ≥ 1، `twin_horizon_seconds` ≥ 30.

### منح الموافقة الموقَّعة (ADR-0027)
البوابة في وضع `advisory-write` لا تقبل مرجع موافقة نصياً: تحتاج منحة موقَّعة من مستوى التحكم (Ed25519) مربوطة بالوسم
والقيمة ومعرّف الطلب والموقع ومدة الصلاحية. البوابة تحمل **المفتاح العام فقط**.
```bash
uao approval-keygen --out /etc/uao/approval-signing.key      # 0600، لا يكتب فوق ملف موجود؛ يطبع {kid, public_key}
export UAO_APPROVAL_SIGNING_KEY_FILE=/etc/uao/approval-signing.key   # على كل نسخ مستوى التحكم
export UAO_APPROVAL_GRANT_TTL=900                                   # اختياري
```
في `gw.yaml`:
```yaml
approval_public_keys: {"<kid>": "<public_key base64>"}   # إلزامي مع advisory-write؛ عدة مفاتيح للتدوير
approval_max_ttl_seconds: 3600                           # اختياري (≤ 86400)
approval_clock_skew_seconds: 30                          # اختياري (0..300)
```
رموز الرفض الجديدة: `APPROVAL_REQUIRED` (لا منحة)، `APPROVAL_INVALID` (توقيع/مفتاح/صيغة)، `APPROVAL_EXPIRED`،
`APPROVAL_MISMATCH` (الوسم/القيمة/الطلب/الموقع مختلف)، `APPROVAL_REUSED` (الموافقة استُخدمت لطلب آخر).
تدوير المفتاح: أضف المفتاح العام الجديد إلى البوابة، ثم بدّل ملف المفتاح على مستوى التحكم، ثم احذف المفتاح العام القديم بعد انقضاء TTL.
عند إعادة تشغيل البوابة تُستعاد الطلبات المطبقة من سجل التدقيق، فلا يُطبَّق طلب مكرر مرتين.

## تسجيل عقدة البوابة في UAO
```bash
uao dist ... enroll --pool ot-gateway --site plant1 --trust high --out ot-enroll.tok
UAO_OT_GATEWAY_TOKEN=… UAO_EGRESS_ALLOWLIST=10.20.0.5:8200 uao worker --enrollment-token-file ot-enroll.tok …
```
خطوات القدرات الموسومة `ot` لا تُجدول إلا على حوض `ot-gateway`. كل كتابة تحتاج موافقتين من شخصين مختلفين
يغطيان الدورين `site_owner` و`safety_officer`.

## رموز الرفض
| الرمز | المعنى | الإجراء |
|---|---|---|
| `READ_ONLY` | البوابة للقراءة فقط | سلوك مقصود؛ تغيير الوضع قرار موقع مكتوب |
| `NOT_ALLOWLISTED` | الوسم غير مسموح | راجع القائمة (تغيير إعداد مُراجع) |
| `SAFETY_TAG_NEVER_WRITABLE` | محاولة كتابة وسم سلامة | لا يُسمح أبداً؛ حقق في مصدر الطلب |
| `OUT_OF_BOUNDS` / `STEP_TOO_LARGE` | خارج الحدود أو قفزة كبيرة | قسّم التغيير على خطوات معتمدة |
| `APPROVAL_REQUIRED` | لا مرجع موافقة | لا تُرسل خارج UAO |
| `RATE_LIMITED` | فاصل الكتابة لم ينقضِ | انتظر |
| `TWIN_REJECTED` | التوأم الرقمي يتوقع تعثراً (مثلاً حرارة زائدة) | لا تكرر؛ افحص الآلة (صيانة) |
| `PLANT_REFUSED` | interlock نشط في الآلة (E-stop، باب حماية، عطل حرارة مقفل) | يُعالج محلياً؛ UAO لا يعيد المحاولة |
| `NOT_SUPPORTED_BY_DESIGN` | أوامر E-stop/start/stop/reset/bypass | غير موجودة عمداً |

## حادثة: إنذار حرارة/اهتزاز
1. سير العمل يقرأ الوسوم ← ينشئ `Alarm` و`MaintenanceRequest` ← مهمة بشرية للفني (رفض ← تصعيد للمدير).
2. الإصلاح وإعادة الضبط **محلياً**؛ إعادة ضبط عطل الحرارة تفشل ما دامت الآلة ساخنة.
3. فحص جودة (`QualityCase`) ثم، إن لزم، نقطة ضبط استشارية بموافقتين؛ تظهر `approval_ref` في سجل البوابة.

## التدقيق
`GET /ot/v1/audit` (نطاق `audit`) يعيد `verify.ok` وآخر ٥٠٠ سجل. السجل JSONL بسلسلة تجزئة؛ أي تعديل يكسر
`verify` عند السجل المعدل. انسخ الملف إلى تخزين WORM خارجي (غير منفذ في المستودع).
