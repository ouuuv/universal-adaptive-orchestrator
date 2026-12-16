# حالة التنفيذ — UAO

آخر تحديث: 2026-12-13 — المرحلة 3أ (الأمن: sandbox، SBOM، تثبيت التدقيق، ABAC).

القاعدة: لا يوضع DONE دون دليل قابل لإعادة التحقق. البوابات غير المنفذة مكتوبة صراحة **لم تُختبر بعد**.

## المراحل

| المرحلة | المحتوى | الحالة | الدليل |
|---|---|---|---|
| 0 | فحص المستودع، تقرير خط الأساس، الحزمة الأصلية، تدقيق خارطة الطريق، التتبع، ADRs، ملفات الحوكمة، CI | منجز (PR #1 مدمج، CI أخضر) | `docs/BASELINE_REPORT_2026-12-13.md`، `TEST_EVIDENCE/baseline/` |
| 1 | مخزن حالة متعدد المحركات، ملكية الأقسام بـfencing، صف الإرسال بالـleases، العمال، outbox/inbox/DLQ، سجل الآثار، الموافقات، الحصص، saga، النسخ/الاستعادة، CLI | منجز على مضيف واحد (PR #7) | `tests/distributed/`، `TEST_EVIDENCE/phase1/`، وظيفة CI `distributed-postgres` |
| 2 | نموذج المؤسسة/المصنع، المهام البشرية، بوابة OT والمحاكي، السيناريوهات | منجز محلياً على محاكيات (فرع `phase2/enterprise-ot`، PR المرحلة 2) | `tests/distributed/test_domain_inproc.py`، `test_ot_gateway.py`، `test_scenarios.py`، `test_http_routes.py`، `TEST_EVIDENCE/phase2/` |
| 3أ | الأمن: sandbox بـbubblewrap، SBOM، تثبيت خارجي لسلسلة التدقيق، ABAC | منجز محلياً (فرع `phase3/security`) | `TEST_EVIDENCE/phase3/` |
| 3ب | الرصد OTel، القياس p50/p95/p99، تمرين RPO/RTO، فشل القاعدة، الواجهة الإدارية الحقيقية | قيد التنفيذ | — |

## ما أُنجز في المرحلة 1 (مع حدوده)

| القدرة | التنفيذ | الاختبار | الحدود |
|---|---|---|---|
| مخزن دائم SQLite/PostgreSQL مع ترحيلات مرقمة قابلة للعكس دون فقد بيانات | `src/uao/store/` | `test_migrations_are_versioned_reversible_and_non_destructive` على المحركين | SQLite للمضيف الواحد فقط |
| مستوى تحكم متعدد النسخ: ملكية أقسام بعقود إيجار وfencing epochs | `src/uao/distributed/coordinator.py` | 3 نسخ كعمليات منفصلة: `kill -9` لنسخة و`SIGSTOP` لأخرى أطول من TTL ثم `SIGCONT`؛ لا تكرار لأحداث `task.succeeded`؛ اختبار تسابق 3 منسقين مع إنهاء عقود قسري | على مضيف واحد؛ **عدة مضيفات لم تُختبر بعد** |
| مستوى التنفيذ: عقد بهوية وتسجيل لمرة واحدة، pools/مواقع/وسوم/ثقة/مستأجر، heartbeat، استرداد العقود، إعادة التوجيه، checkpoints | `src/uao/distributed/worker.py`، `control.py` | قتل عامل أثناء مهمة → إكمال على عامل آخر من آخر checkpoint؛ تقرير قديم بعد الاسترداد يُخزن ولا يُطبق | حدود CPU/RAM لكل عقدة غير مطبقة (slots فقط) |
| عدم تكرار الآثار الخارجية | سجل الآثار + `reconcile_operation` + موافقة `reconcile` | حقن عطل `crash_after_effect` و`crash_after_begin` → عدد الطلبات المقاس عند النظام الخارجي = 1 | يتطلب أن يحترم الهدف `Idempotency-Key` أو يوفر استعلام حالة |
| انقطاع بين المواقع | `safe_stop` و`store_and_forward` مع spool محلي | قطع فعلي عبر وكيل TCP ثم استعادة | محاكاة على مضيف واحد |
| تصريف/ترقية/إلغاء تسجيل العقد مع تدقيق | `node_admin`، `--exit-when-drained` | ترقية 0.2.0→0.3.0 بنفس الهوية؛ إلغاء الاعتماد بعد الإزالة | — |
| Outbox/Inbox/DLQ، ترتيب لكل سير عمل، إعادة تشغيل | `outbox.py` | webhooks فاشلة ثم ناجحة، DLQ ثم replay، إزالة تكرار inbox | at-least-once فقط، لا ادعاء exactly-once |
| إيقاف/استئناف/إلغاء، retry مع backoff، saga تعويض عكسي، مهل، ميزانية، حصص، back-pressure (429) | `coordinator.py` | `test_core_inproc.py` | حدود لكل قدرة/عقدة جزئية |
| موافقات بشخصين، فصل الواجبات، ربط بالنطاق (scope_hash) | `control.py` | `test_two_person_approval_with_scope_binding` | المناوبات والتصعيد في المرحلة 2 |
| عزل المستأجرين وRBAC | `control.py` | `test_tenant_isolation_and_role_checks` | ABAC أُضيف في المرحلة 3أ (ADR-0023) |
| حماية SSRF للاتصالات الصادرة، منع تتبع إعادة التوجيه | `src/uao/security/egress.py` | `tests/distributed/test_egress.py` | DNS rebinding خطر متبقٍ موثق؛ موصل HTTP وموصل بوابة OT مربوطان في المرحلة 2 (`UAO_EGRESS_ENFORCE=1` افتراضياً في العمال) |
| سجل تدقيق بسلسلة بصمات منفصل عن السجلات | `audit.py` | كشف التعديل | التثبيت الخارجي أُضيف في المرحلة 3أ (ADR-0022) |
| نسخ احتياطي/استعادة منطقية عبر المحركين | `backup.py` | `test_backup_restore_roundtrip`، `test_dr_drill.py` | تمرين كارثة بقياس RPO/RTO على المحركين (`TEST_EVIDENCE/p10-103/`)؛ PITR وتعدد المضيفات لم يُختبرا |
| API + CLI (`uao server|worker|dist`) | `server.py`، `ctl.py` | `test_cli_against_live_cluster` | الواجهة الإدارية `/admin` تعمل على API الحقيقي (ADR-0031، `test_admin_console_browser.py`)؛ الدخول بلصق token دون OIDC |

## ما أُنجز في المرحلة 2 (مع حدوده)

| القدرة | التنفيذ | الاختبار | الحدود |
|---|---|---|---|
| نموذج كيانات المؤسسة/المصنع (موقع، إدارة، موظف، مورد، مادة، خط، معدة، أمر عمل، أمر شراء، فحص جودة…) بإصدارات وآلات حالة وأرشفة وتصدير/استيراد ذري | `src/uao/domain/`، ترحيل M2 | `test_domain_inproc.py` (25 اختباراً) على SQLite وPostgreSQL | API وCLI فقط؛ **واجهة إدارة النموذج لم تُبنَ بعد** (المرحلة 3) |
| مستوى المعرفة: حقائق بمصدر ونسخة ومالك وتاريخ ونطاق ووسم ثقة، مع إحلال الحقائق | `domain/service.py` (ADR-0017) | `test_provenance_trust_and_fact_supersession` | لا بحث دلالي |
| مهام بشرية: إسناد بالمناوبات، قبول حصري، رفض، تصعيد بالمهلة، فصل واجبات، إلغاء | `domain/humantasks.py`، `coordinator.py` (ADR-0018) | اختبارات المهام البشرية في `test_domain_inproc.py` والسيناريوهات | **لا إشعارات** (بريد/رسائل) |
| بوابة OT منفصلة كعملية مستقلة: قراءة فقط افتراضياً، allowlist للوسوم، حدود قيم ومعدل تغيير، رفض أي أمر تشغيل/تجاوز/E-stop، موافقة بدورين (`site_owner` + `safety_officer`)، تشغيل تجريبي على Digital Twin قبل الكتابة، سجل تدقيق بسلسلة بصمات | `src/uao/ot/gateway.py` (ADR-0019 المعدِّل لـ0011) | `test_ot_gateway.py` (28 اختباراً) | الخلفية محاكٍ فقط؛ **مشغلات OPC UA/MQTT/PLC حقيقية غير منفذة ولم تُختبر**؛ البوابة لا تستطيع التحقق من `approval_ref` مقابل UAO (تثق بالرمز المميز للخدمة) |
| محاكي منشأة بـinterlocks مستقلة عن UAO (حرارة/ضغط، عطل مقفل حتى إعادة ضبط محلية) | `src/uao/ot/plant.py` | `test_plant_interlocks_are_independent_of_uao`، `test_overtemp_fault_latches_until_local_reset` | نموذج فيزيائي مبسط |
| فرض pool `ot-gateway` وثقة `high` لقدرات OT، ورفض أي pool آخر | `control.py` | `test_scenarios.py` (رفض تجاوز الـpool) | — |
| موصل HTTP بمسارات REST وIdempotency-Key وtraceparent ومنع إعادة التوجيه، ومحاكي ERP (أوامر شراء، استلام، فواتير، دفع بموافقة، مخزون، موظفون) مع حقن أعطال | `connectors/http.py`، `src/uao/sim/erp.py` (ADR-0020) | `test_http_routes.py`؛ سيناريو مشتريات حتى الدفع مع ضياع الاستجابة بعد الإيداع → مصالحة، عدد أوامر الشراء المقاس عند ERP = 1 | ERP محاكٍ؛ **لا ERP حقيقي** |
| سيناريو مصنع: إنذار → صيانة (رفض + تصعيد) → جودة → نقطة ضبط بموافقة دورين → تسليم؛ وكتابة ترفضها interlocks المنشأة | `tests/distributed/test_scenarios.py` | على SQLite وPostgreSQL | محاكاة على مضيف واحد |

## ما أُنجز في المرحلة 3أ (مع حدوده)

| القدرة | التنفيذ | الاختبار | الحدود |
|---|---|---|---|
| صندوق عزل bubblewrap: بلا شبكة، بلا رؤية لملفات المضيف أو بيئته، ربط للقراءة فقط، حدود CPU/ذاكرة/ملفات/وقت، يرفض التشغيل عند غيابه | `src/uao/security/sandbox.py` (ADR-0021) | `tests/security/test_sandbox.py` (10 اختبارات)؛ CI يثبت bubblewrap ويفرض `UAO_REQUIRE_SANDBOX=1` | لا seccomp ولا `RLIMIT_NPROC`؛ ليس بديلاً عن VM/gVisor للشيفرة العدائية (غير مُختبر) |
| موصلات process داخل الصندوق افتراضياً في العمال الموزعين؛ رفض طلب الشبكة | `connectors/process.py`، `worker.py` | `test_process_connector_runs_inside_sandbox_when_required`، `test_distributed_worker_enables_sandbox_by_default` | — |
| اختبار المستورد في العزل (INSPECTED → TESTED) مع تدقيق | `importer.py`، `POST /api/imports/{id}/test` | `test_quarantined_import_is_tested_only_in_isolation` | process-json-stdio فقط |
| SBOM بصيغة CycloneDX 1.5 (purl، ترخيص، SHA-256) | `tools/sbom.py` | `tests/security/test_sbom.py`؛ يُولَّد ويُرفع في CI | فحص الثغرات مقابل OSV ليس بوابة بعد |
| تثبيت خارجي لسلسلة التدقيق بـHMAC يكشف الاقتطاع وإعادة الكتابة الكاملة | `distributed/audit.py`، `uao audit-verify` (ADR-0022) | `tests/distributed/test_audit_anchor.py` على المحركين | نافذة التعرض = فترة التثبيت؛ مسار الشاهد غير مُختبر؛ WORM غير مُختبر |
| ABAC: المواقع والتصنيف/التصريح على كل قراءة وكتابة (404 للمخفي)، منع التصدير، توجيه OT حسب الموقع، موافقات حسب الموقع | `security/abac.py`، `domain/service.py`، `control.py` (ADR-0023) | `tests/distributed/test_abac.py` على المحركين | قوائم سير العمل/المهام/التدقيق غير مرشحة حسب الموقع (عولج في المرحلة 3ب، ADR-0025)؛ لا قواعد زمنية/سياقية |

## إصلاح CI: حبس قفل الكتابة في SQLite (ADR-0024)

- العَرَض: فشل متقطع في `tests (py3.14)` على `main` (`de2ac40`) في
  `test_multi_replica_crash_and_pause_failover_without_duplicates[sqlite]`
  ([run 49102202060](https://github.com/uooouy/universal-adaptive-orchestrator/actions/runs/49102202060)).
- السبب الجذري: `BEGIN IMMEDIATE` يأخذ قفل الكتابة العام لقاعدة SQLite (قفل POSIX على البايت 120 من `-shm`).
  نسخة مُجمَّدة بـSIGSTOP **داخل** المعاملة لا تحرر القفل أبداً (النواة تحرره عند الخروج فقط)، فتتجوع بقية النسخ.
  التوقيت يحدد هل التجميد داخل المعاملة أم خارجها، لذلك كان الفشل متقطعاً. PostgreSQL غير متأثر (مهلات الجلسة على الخادم).
- الإصلاح: `src/uao/store/sqlite_fence.py` — سجل كتّاب بنبض، ومراقب يقتل (SIGKILL عبر pidfd) حامل القفل فقط إذا كان
  مسجلاً ومطابق الهوية (boot id، PID namespace، وقت البدء) وحبس القفل طوال نافذة التوقف ونبضه قديم. يُقرأ الحامل من
  `/proc/locks` دون فتح واصف على `-shm` (إغلاق أي واصف يُسقط أقفال POSIX الخاصة بالعملية).
- الاختبار: `test_replica_frozen_inside_write_tx_does_not_starve_survivors` (sqlite/postgresql) أحمر قبل الإصلاح
  وأخضر بعده، و`tests/distributed/test_sqlite_fence.py` (11). الأدلة: `TEST_EVIDENCE/phase3/sqlite-fence/README.md`.
- الحدود: مضيف واحد فقط (2 CPU)؛ متغير PostgreSQL يعمل في CI فقط؛ التعافي متعدد المضيفين UNTESTED_GATE.

## المرحلة 3ب: نطاق الموقع لسير العمل والمهام والموافقات والتدقيق (ADR-0025)

| القدرة | التنفيذ | الاختبار | الحدود |
|---|---|---|---|
| تسجيل مواقع سير العمل عند الإرسال (بعد حل التوجيه: وسم البوابة، موقع المكلَّف للخطوة البشرية) | الترحيل 3 `uao_workflow_sites`، `control.py` | `test_workflow_site_scope_is_recorded_from_resolved_routing` | — |
| المبدأ المقيد بموقع يرى سير العمل (المهام، الأحداث، التتبع، الأوامر، القائمة) فقط إذا كانت كل مواقعه مصرحاً بها؛ وإلا 404 | `get_workflow`/`events`/`trace`/`command`/`list_workflows` | `test_workflow_reads_and_listings_are_site_scoped`، `test_http_site_scope.py` (HTTP حقيقي) على المحركين | سير عمل يخلط خطوات بلا موقع مع خطوات `plant1` مخفي عن مبدأ `plant1` |
| الإرسال مقيد بمواقع المبدأ (403 دون كتابة) | `submit_workflow` | `test_site_restricted_principals_submit_only_to_their_sites` | — |
| قائمة الموافقات وقائمة التدقيق مرشحتان حسب الموقع | `list_approvals`، `visible_audit_rows` | `test_approval_listing_is_site_scoped`، `test_audit_listing_is_site_scoped_for_restricted_auditors` | صفوف تدقيق الكيانات مخفية عن المدقق المقيد بدلاً من ترشيحها فردياً |
| الإغلاق عند الشك: سير العمل القديم (قبل الترحيل 3) مخفي عن المقيدين | — | `test_legacy_workflows_without_site_scope_fail_closed` | يحتاج إعادة إرسال من مسؤول لرؤيته |

الحالة: في الشيفرة + مغطى باختبارات + نجح محلياً (مضيف واحد، SQLite؛ PostgreSQL في CI فقط). الأدلة: `TEST_EVIDENCE/phase3/abac-site-scope/README.md`.

## المرحلة 3ب-2: اتساق نطاق الموقع على كل المسارات (ADR-0026)

نتيجة تدقيق كل مسارات القراءة والكتابة بعد ADR-0025: أربع ثغرات كانت مقيدة بالمستأجر فقط وأُغلقت.

| المسار | الثغرة قبل الإصلاح | بعد الإصلاح | الاختبار |
|---|---|---|---|
| قرار الموافقة | موافقة بلا موقع في السياق (`requires_approval`، التسوية) لسير عمل `plant2` يقررها مُعتمِد `plant1` | 404 إذا كان سير العمل مخفياً (نفس جواب المعرّف غير الموجود) | `test_approval_without_context_site_is_scoped_by_its_workflow` |
| المهام البشرية (قائمة/عرض/قبول/رفض/إكمال/إعادة إسناد) | غير مرشحة حسب الموقع | مرشحة حسب سير العمل؛ 404 للمخفي | `test_human_tasks_are_scoped_by_their_workflow` |
| قائمة الرسائل الميتة | حمولات مواقع أخرى ظاهرة | رسائل سير العمل المرئي فقط | `test_dead_letters_are_scoped_by_their_workflow` |
| العقد (قائمة/سجل/تصريف) | كل العقد ظاهرة وقابلة للتصريف | عقد مواقع المبدأ فقط؛ 404 لغيرها | `test_nodes_are_scoped_by_their_site` |

إضافة: اختبار صريح لسير العمل المختلط (خطوات بموقع وخطوات بلا موقع)، واختبار تراجع الترحيل 3 (القراءات المقيدة تفشل بخطأ ولا تُرجع بيانات غير مرشحة، ثم إعادة الترحيل تعيد النطاق نفسه)، واختبار المسارات عبر HTTP حقيقي.
تغيير توقع: المُعتمِد من موقع آخر يحصل الآن على 404 بدل 403 (ما زال رفضاً؛ بلا كشف وجود).

الحالة: في الشيفرة + مغطى باختبارات (4 منها حمراء قبل الإصلاح) + نجح محلياً على SQLite (مضيف واحد)؛ PostgreSQL في CI فقط. الأدلة: `TEST_EVIDENCE/phase3/abac-site-scope-consistency/README.md`.

## المرحلة 3ب-3: منح الموافقة الموقَّعة والتحقق المستقل في بوابة OT (ADR-0027)

| القدرة | قبل | بعد | الاختبار |
|---|---|---|---|
| التحقق من الموافقة في البوابة | أي نص غير فارغ في `approval_ref` يكفي | منحة Ed25519 موقَّعة من مستوى التحكم، والبوابة تحمل المفتاح العام فقط | `test_gateway_refuses_unsigned_or_forged_approval_references` (أحمر قبل الإصلاح) |
| ربط الموافقة بالطلب | لا ربط | الوسم، القيمة، معرّف الطلب، الموقع، العملية، مدة الصلاحية | `test_gateway_refuses_grants_bound_to_something_else`، `..._expired_...` |
| استخدام واحد للموافقة | لا | موافقة واحدة = طلب واحد، حتى بعد إعادة تشغيل البوابة (من سجل التدقيق) | `test_one_approval_authorises_one_request_even_across_restarts` |
| إصدار المنحة | — | فقط لموافقة `APPROVED` لنفس المهمة والمستأجر، يُعاد فحصها عند الإرسال | `test_control_plane_signs_a_grant_...`، `test_no_grant_without_...` (المحركان) |
| المفتاح | — | `uao approval-keygen` (0600، لا كتابة فوق ملف)؛ `UAO_APPROVAL_SIGNING_KEY_FILE` | `test_signing_key_file_...`، `test_keygen_cli_...` |

تغيير كاسر مقصود: إعداد بوابة `advisory-write` يتطلب `approval_public_keys`. اعتماد جديد: `cryptography`.
الحدود: المحاكي فقط (لا PLC حقيقي)؛ المنحة تربط المدخل المحلول وليس القالب المعروض على المعتمِد؛ لا KMS/HSM حقيقي (عائق خارجي)؛ لا تدوير آلي للمفاتيح.
الحالة: في الشيفرة + مغطى باختبارات + نجح محلياً (مضيف واحد). الأدلة: `TEST_EVIDENCE/phase3/approval-grants/README.md`.

## المرحلة 3ب-4: قواعد السياق والوقت على المستخدمين (ADR-0028)

| القدرة | قبل | بعد | الاختبار |
|---|---|---|---|
| فترة صلاحية الاعتماد | غير موجودة | `not_before`/`not_after` مع إزاحة إلزامية، وتسري على المدير أيضاً | `test_validity_bounds_are_half_open`، `test_expiry_also_binds_admins_...` |
| نوافذ الوصول (ورديات) | غير موجودة | `access_windows` بمنطقة IANA، مع التوقيت الصيفي والنوافذ العابرة لمنتصف الليل | `test_window_*`، `test_overnight_window_*` |
| شبكات المصدر | غير موجودة | `source_networks` CIDR على عنوان المقبس فقط، مع تجاهل `X-Forwarded-For` | `test_http_routes_use_the_socket_peer_not_forwarding_headers` |
| نقطة التطبيق | — | `authenticate` واحدة لكل مسارات HTTP (سير العمل، المهام، الأحداث، التتبع، الموافقات، التدقيق، الإرسال، العقد) | الاختبار نفسه على 4 مسارات |
| الفشل الآمن | — | القاعدة التالفة أو المنطقة المجهولة أو العنوان المجهول تؤدي إلى رفض، والإدخال غير الصالح يُرفض عند الإنشاء (400) | `test_malformed_*` (21 حالة) |
| التدقيق | — | `auth.context_denied` مرة واحدة لكل مستخدم وسبب كل 60 ثانية (بلا إغراق) | `test_authenticate_enforces_time_rules_and_audits_...` |

التوافق: المستخدمون الحاليون لا يتأثرون، ولا توجد ترحيلات للمخطط لأن السمات محفوظة في `attrs_json`.
الحدود: القرار لكل طلب وليس لسير عمل قيد التشغيل؛ لا قائمة وكلاء موثوقين؛ لا واجهة لتعديل السمات (الإبطال ثم إعادة الإنشاء)؛ ساعة الخادم يُفترض أنها متزامنة عبر NTP دون تحقق؛ ادعاءات IdP الخارجي غير مستهلكة (عائق خارجي).
الحالة: في الشيفرة + مغطى باختبارات + نجح محلياً (مضيف واحد، 36 حالة ×3 على py3.14 وpy3.12). الأدلة: `TEST_EVIDENCE/phase3/access-context/README.md`.

## العوائق الخارجية (سجل)

| المعرف | الاعتماد الخارجي | الدليل/التاريخ | المحاولات | البدائل المدروسة | الإجراء الخارجي المطلوب |
|---|---|---|---|---|---|
| A-12.3، UAO-P12-101، NFR-AVAIL (متعدد المضيفين) | مضيفان/آلتان افتراضيتان حقيقيتان على الأقل بشبكة بينهما | 2026-12-14: البيئة مضيف واحد، 2 vCPU، ~7 GB، لا VMs ولا Docker، لا sudo | اختبارات متعددة العمليات على مضيف واحد (ناجحة) | مساحات أسماء الشبكة تحتاج صلاحيات؛ العمليات على مضيف واحد ليست تعدد مضيفين | توفير ≥2 مضيف/VM مع وصول SSH أو مشغل CI ذاتي متعدد الأجهزة |
| تكامل IdP (OIDC/SAML) لسمات ABAC | مزود هوية حقيقي وبيانات اعتماد عميل | 2026-12-14: لا توجد بيانات اعتماد IdP في البيئة ولا اتصال بأنظمة إنتاجية مسموح | السمات تُدار محلياً عبر `attrs` للمبادئ | محاكي OIDC محلي يثبت المنطق فقط ولا يُعد تكاملاً حقيقياً | توفير مستأجر IdP تجريبي وبيانات اعتماد عبر أسرار CI |
| مزود LLM حقيقي | مفتاح API لمزود نموذج | 2026-12-14: لا مفاتيح في البيئة | المخطط الحتمي والمحاكيات | المحاكي يختبر الواجهة لا جودة النموذج | توفير مفتاح عبر أسرار CI لبيئة اختبار |

## تقسيم المهام والملكية

المنفذ الوحيد لهذا المستودع: الوكيل A. لا يوجد عاملان يكتبان في الوحدة نفسها؛ كل مرحلة في فرع مستقل وPR مستقل.

| Work IDs | الوحدات/الملفات المملوكة | شروط القبول | الاختبارات |
|---|---|---|---|
| UAO-P01-007، UAO-P00-004، UAO-P03-103، UAO-P03-102 | `spec/baseline/`، `roadmap/`، `tools/`، ملفات الحوكمة، `.github/` | بصمة ZIP مطابقة؛ نسخة نشطة بلا دورات؛ CI أخضر | `tests/test_baseline_integrity.py`، وظيفة `baseline-integrity` |
| UAO-P03-101، UAO-P06-101..108، UAO-P11-101/102 | `src/uao/store/`، `src/uao/distributed/` | اختبارات متعددة العمليات على SQLite وPostgreSQL | `tests/distributed/` |
| UAO-P07-101، UAO-P06-109، UAO-P04-101..104، UAO-P11-103/104 | `src/uao/domain/`، `src/uao/ot/`، `src/uao/sim/` | سيناريوهات end-to-end | `tests/distributed/test_domain_inproc.py`، `test_ot_gateway.py`، `test_scenarios.py`، `test_http_routes.py` |
| UAO-P08-101..104، UAO-P10-101..103، UAO-P09-101 | `src/uao/security/`، `src/uao/telemetry/`، `benchmarks/`، `src/uao/web/` | اختبارات سلبية، قياسات بمخرجات خام | `tests/security/`، `TEST_EVIDENCE/` |

## البوابات

| البوابة | الحالة |
|---|---|
| الحزمة الأصلية بالبصمة الصحيحة | منجز — CI `baseline-integrity` |
| 119 عنصراً محفوظة + إضافات بمعرفات فريدة | منجز — `roadmap/ROADMAP.active.csv` (153 عنصراً، بلا دورات) |
| CI أخضر على Python 3.12 و3.14 | منجز للمرحلة 0؛ المرحلة 1 عبر PR #7 |
| اختبارات موزعة على PostgreSQL 16 في CI | وظيفة `distributed-postgres` (PR #7) |
| منع Split-Brain بعدة نسخ (عمليات) | مُختبر على مضيف واحد |
| تشغيل على أجهزة/VMs متعددة فعلية | **لم تُختبر بعد** (لا توجد بنية مصرح بها في هذه البيئة) |
| TLS بين المضيفات / mTLS للعقد | **لم تُختبر بعد** |
| فشل قاعدة البيانات أثناء التشغيل | **لم يُختبر بعد** (المرحلة 3) |
| قياس الأداء p50/p95/p99 | **لم يُقس بعد** (المرحلة 3) |
| RPO/RTO | **مُقاس محلياً على مضيف واحد** (`TEST_EVIDENCE/p10-103/dr-drill.md`)؛ لم يُقس على مضيفات منفصلة أو مع PITR |
| Docker/Kubernetes | **لم تُختبر بعد** (Docker غير متاح) |
| OT على معدات/PLC حقيقية أو OPC UA/MQTT | **لم تُختبر بعد** (محاكٍ فقط، ADR-0019) |
| تكامل مع ERP حقيقي | **لم يُختبر بعد** (محاكٍ فقط) |

## مخاطر متبقية معروفة

- الضمان at-least-once: تنفيذ مهمة متساوية قد يتكرر بعد استرداد العقد؛ الآثار غير المتساوية تحميها سجلات الآثار والمصالحة فقط إن احترم النظام الهدف مفتاح idempotency.
- نسخة مستوى تحكم متجمدة قد ترسل رسالة outbox مرة إضافية قبل اكتشاف فقد الملكية؛ المستهلك يزيل التكرار بـ`message_id`.
- `safe_stop` يفترض انحرافاً محدوداً في معدل الساعات بين العقدة ومستوى التحكم (ليس تزامناً).
- SQLite مدعوم للمضيف الواحد فقط.
- سياج SQLite (ADR-0024) يحول كاتباً متجمداً إلى انهيار بعد `max(2×partition_ttl, 5s)`؛ لا يقتل عمليات غير مسجلة (أدوات المشغل/النسخ الاحتياطي) بل يسجل تحذيراً فقط، فتبقى قادرة على إيقاف الكتابة.
- بوابة OT تقبل `approval_ref` دون تحقق مستقل منه لدى UAO؛ الحماية الفعلية هي interlocks المنشأة وحدود البوابة وتشغيل الـtwin، وليست موافقة UAO.
- المحاكيات (المنشأة وERP) لا تمثل سلوك الأنظمة الحقيقية في التوقيت والأعطال.
- الاختبارات جرت على جهاز واحد (2 CPU، ~8GB) مشترك؛ التوقيتات ليست قياسات أداء.
