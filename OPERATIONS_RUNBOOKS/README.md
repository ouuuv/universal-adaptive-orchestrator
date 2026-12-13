# Operations runbooks

| Runbook | Scope | Status |
|---|---|---|
| [control-plane.md](control-plane.md) | تشغيل النسخ، الملكية، سقوط/تجمد نسخة، التدقيق | مُختبر على مضيف واحد |
| [nodes.md](nodes.md) | تسجيل، تصريف، ترقية متدحرجة، إزالة، LOST | مُختبر على مضيف واحد |
| [reconciliation.md](reconciliation.md) | الآثار غير المعروفة والمصالحة البشرية | مُختبر |
| [outbox-dlq.md](outbox-dlq.md) | webhooks، إعادة المحاولة، DLQ | مُختبر |
| [backup-restore.md](backup-restore.md) | نسخ واستعادة | الاستعادة مُختبرة؛ RPO/RTO لم يُقس |
| [domain-model.md](domain-model.md) | الكيانات، العلاقات، الحقائق والمصدر، التصدير/الاستيراد | مُختبر |
| [human-tasks.md](human-tasks.md) | القبول/الرفض/التصعيد/المناوبات/إعادة الإسناد | مُختبر |
| [ot-gateway.md](ot-gateway.md) | تشغيل بوابة OT، رموز الرفض، حوادث المصنع | مُختبر على المحاكي فقط |
| [sandbox.md](sandbox.md) | صندوق العزل bubblewrap واختبار المستورد | مُختبر محلياً وفي CI |
| [audit-anchoring.md](audit-anchoring.md) | تثبيت سلسلة التدقيق خارجياً والتحقق | مُختبر؛ الشاهد غير مُختبر |
| [abac.md](abac.md) | المواقع والتصنيف والموافقات حسب الموقع | مُختبر |
