# دليل تشغيل: النسخ الاحتياطي والاستعادة

الحالة: الاستعادة الكاملة (SQLite↔PostgreSQL) مُختبرة آلياً (`test_backup_restore_roundtrip`)؛ **قياس RPO/RTO لم يُنفّذ بعد** (المرحلة 3).

```bash
uao dist --store "$UAO_STORE_URL" backup /backups/uao-$(date +%F).jsonl.gz     # تصدير منطقي مع sha256 ختامي
# الاستعادة فقط إلى مخزن فارغ:
uao dist --store "$NEW_STORE_URL" restore /backups/uao-2026-12-13.jsonl.gz
uao dist --server URL --token-file admin.tok audit verify
```
- أوقف نسخ مستوى التحكم أثناء الاستعادة؛ الاستعادة تمسح عقود الأقسام فتُستحوذ من جديد بعد التشغيل.
- التصدير المنطقي ليس لحظياً عبر كل الجداول تحت الكتابة؛ لنسخ متسقة تحت الحمل استخدم `pg_dump`/PITR الأصلي لـPostgreSQL (لم يُختبر هنا).
