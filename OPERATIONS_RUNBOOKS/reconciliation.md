# دليل تشغيل: مصالحة الآثار الجانبية (NEEDS_RECONCILIATION)

متى: مهمة غير متساوية (non-idempotent) بدأ أثرها (`effects-begin`) ولم يُعرف أكان قد طُبّق قبل فقد العقدة.

1. إن أعلنت القدرة `reconcile_operation` تُرسَل تلقائياً مهمة استعلام حالة للقراءة فقط؛ لا تدخل بشري.
2. وإلا تتحول المهمة إلى `NEEDS_RECONCILIATION` وتُنشأ موافقة من نوع `reconcile`:
   ```bash
   uao dist ... approvals list
   # تحقّق في النظام الهدف (بمفتاح Idempotency-Key = idempotency_key للمهمة) ثم:
   uao dist ... approvals approve <approval_id> --resolution applied      # الأثر حدث: تُعلَّم المهمة ناجحة دون إعادة تنفيذ
   uao dist ... approvals approve <approval_id> --resolution not_applied  # لم يحدث: تُعاد جدولتها مرة واحدة
   ```
3. لا تختر `not_applied` دون تحقق؛ هذا هو الموضع الوحيد الذي قد ينتج فيه تكرار بقرار بشري.
4. مُختبر: `test_unknown_effect_without_reconcile_needs_human_and_resumes`، `test_side_effect_not_duplicated_after_worker_crash`.
