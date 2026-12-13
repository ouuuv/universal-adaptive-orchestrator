# دليل تشغيل: المهام البشرية (المسؤولية، الرفض، التصعيد، المناوبات)

النطاق: `/v1/human-tasks/*` و`uao dist htask …` (ADR-0018). مُختبر في `test_domain_inproc.py` و`test_scenarios.py`.

## للعامل/الفني
```bash
uao dist --server URL --token-file me.tok htask mine
uao dist ... htask accept <htask_id>
uao dist ... htask complete <htask_id> --output '{"fixed": true, "notes": "bearing replaced"}'
uao dist ... htask refuse <htask_id> --reason "missing spare part"
```
- القبول حصري: إن قبلها شخص آخر أولاً تحصل على `409`.
- المخرجات تُتحقق مقابل `output_schema` للخطوة؛ عند `400` صحّح الحقول.
- الرفض يتطلب سبباً (٣ أحرف على الأقل) ويُصعّد فوراً.

## للمشغل
- `htask list` يعرض كل المهام؛ `UNASSIGNED` تعني: لا أحد مؤهل في المناوبة الآن. يُعاد الفحص كل ٣٠ ثانية تلقائياً.
- إعادة الإسناد: `uao dist ... htask reassign <htask_id> --person Person:tech7 --reason "on site"` (دور operator).
- سلسلة التصعيد تُعرّف في الخطوة: `escalation: [{"manager": true}, {"role": "maint-supervisor"}]`،
  مع `escalate_after_seconds` (عدم القبول) و`complete_within_seconds` (التأخر في الإنجاز).
- `forbid_requester: true` يستبعد صاحب سير العمل حتى لو كان يحمل الدور (فصل المهام).

## تحقيق
- `htask show <id>` يعرض `history` (created/accepted/refused/escalated/completed) و`level`.
- سجل التدقيق: `uao dist ... audit verify` يتضمن `human_task.*`.

## حدود معروفة
لا توجد إشعارات بريد/محادثة (غير منفذة)؛ لا تقويم عطلات؛ المناوبات بتوقيت UTC مع `utc_offset_minutes`.
