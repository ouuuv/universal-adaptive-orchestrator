# دليل تشغيل: تثبيت سلسلة التدقيق خارجياً (anchoring)

النطاق: ADR-0022. مُختبر في `tests/distributed/test_audit_anchor.py` على SQLite وPostgreSQL. مسار الشاهد (witness)
**غير مُختبر**.

## التفعيل
```bash
head -c 32 /dev/urandom > /secure/audit-anchor.key   # 32 بايت على الأقل؛ أقصر من ذلك يُرفض
chmod 600 /secure/audit-anchor.key
export UAO_AUDIT_ANCHOR_FILE=/anchors/uao-audit.anchors.jsonl
export UAO_AUDIT_ANCHOR_KEY_FILE=/secure/audit-anchor.key
export UAO_AUDIT_ANCHOR_INTERVAL=60                  # ثوانٍ؛ هي نافذة التعرض
# اختياري:
export UAO_AUDIT_WITNESS_URL=https://witness.example.internal/anchors
export UAO_AUDIT_WITNESS_TOKEN_FILE=/secure/witness.token
```
- ضع ملف الـ anchors والمفتاح على تخزين **منفصل** عن قاعدة البيانات وبصلاحيات مختلفة (يُفضّل WORM).
- كل النسخ يمكنها الكتابة لنفس الملف (قفل `flock`) إن كان على نظام ملفات مشترك يدعم القفل.

## التحقق
```bash
uao audit-verify --store "$UAO_STORE_URL" --anchors "$UAO_AUDIT_ANCHOR_FILE" --key-file "$UAO_AUDIT_ANCHOR_KEY_FILE"
echo $?   # 0 سليم، 2 فشل
```
أو `GET /v1/audit/verify` (دور auditor).

## تفسير المشاكل
| الرمز | المعنى | الإجراء |
|---|---|---|
| `bad_mac` | سطر anchor عُدّل أو المفتاح خاطئ | تحقق من المفتاح؛ اعتبره حادثاً أمنياً |
| `anchor_chain_broken` | حُذف/أُدرج سطر في ملف الـ anchors | حادث أمني |
| `anchored_record_missing` / `record_count_changed` | سجلات تدقيق حُذفت (اقتطاع) | حادث أمني؛ استعد من نسخة احتياطية |
| `anchored_hash_mismatch` | أُعيدت كتابة السلسلة | حادث أمني |

عند الحادث: جمّد صلاحيات الكتابة على القاعدة، احفظ نسخة من القاعدة والملف، لا تُصلح السلسلة يدوياً.

## تدوير المفتاح
أوقف النسخ، تحقق بالمفتاح القديم، احفظ الملف القديم أرشيفاً، ابدأ ملفاً جديداً بمفتاح جديد. (إجراء غير مؤتمت ولم يُختبر.)
