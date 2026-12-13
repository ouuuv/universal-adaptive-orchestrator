# دليل تشغيل: العقد/العمال (تسجيل، تصريف، ترقية، إلغاء)

النطاق: `uao worker` (ADR-0009). مُختبر بعمليات منفصلة على مضيف واحد: `test_node_drain_upgrade_and_deregister`.

## تسجيل عقدة
```bash
uao dist --server URL --token-file admin.tok enroll --pool default --site plant-1 --trust standard --label zone=z1 --out enroll.tok
uao worker --server http://cp-a:8080 --server http://cp-b:8080 \
  --enrollment-token-file enroll.tok --credential-file /var/lib/uao/node.cred.json \
  --name edge-01 --slots 4 --spool /var/lib/uao/spool.db --version 0.2.0
```
رمز التسجيل لمرة واحدة؛ الحوض والموقع والثقة يحددها الرمز لا العقدة.

## ترقية متدحرجة (rolling upgrade)
1. `uao dist ... node drain <node_id> --reason "upgrade 0.3.0"` — لا مطالبات جديدة؛ المهام الجارية تكتمل.
2. إن شُغّل العامل بـ`--exit-when-drained` فسيخرج برمز 0 بعد انتهاء عقوده.
3. ثبّت الإصدار الجديد ثم شغّل بنفس `--credential-file` و`--version 0.3.0` (لا حاجة لرمز تسجيل).
4. `uao dist ... node undrain <node_id>`؛ تحقق من `nodes` ومن `node history <node_id>` (يظهر `re-registered` بالإصدارين).

## إزالة عقدة
`uao dist ... node deregister <node_id>` — مرفوض إن كانت لديها عقود نشطة (صرّفها أولاً). يُلغى اعتمادها فوراً ويتوقف العامل.

## عقدة مفقودة (LOST)
بعد `UAO_NODE_TTL` بلا heartbeat تُعلَّم LOST، وتُستعاد عقودها بعد `UAO_LEASE_TTL`: المهام المتساوية (idempotent) تُعاد جدولتها من آخر checkpoint، وغير المتساوية تمر بالمصالحة (انظر `reconciliation.md`).
