# مصفوفة المسؤوليات ومسارات التصعيد (UAO-P00-002)

> مولّدة من `governance/responsibility_matrix.yaml` بواسطة `tools/build_governance.py`؛ لا تُحرَّر يدوياً.
> **الحالة: DRAFT_AWAITING_OWNER_APPROVAL** — مسودة تنتظر اعتماد مالك المشروع؛ لا تُعد معتمدة قبل تسجيل القرار في `roadmap/decisions/`.

R = منفذ، A = صاحب القرار (واحد فقط)، C = يُستشار، I = يُبلَّغ.

## الأدوار وشاغلوها

| الدور | الشاغل | أدوار المنصة | قيود |
|---|---|---|---|
| مالك المشروع / مالك المنصة | owner of the ouuuv GitHub organization (personal account unconfirmed, see open_questions Q1) | `admin` | - |
| مالك المنتج | غير معيّن؛ يشغله مؤقتاً: مالك المشروع / مالك المنصة | `admin` | - |
| مدير البرنامج | غير معيّن؛ يشغله مؤقتاً: مالك المشروع / مالك المنصة | `viewer`, `auditor` | - |
| المنفذ (وكيل التنفيذ) | implementing agent, commits as uooouy | - | cannot approve its own work, cannot close a Work ID on its own, cannot merge with a failing or running check |
| مراجع مستقل | **غير معيّن — لا بديل** | `auditor` | must not have authored the change under review |
| مسؤول الأمن | غير معيّن؛ يشغله مؤقتاً: مالك المشروع / مالك المنصة | `auditor`, `safety_officer` | - |
| مالك الموقع (OT) | **غير معيّن — لا بديل** | `site_owner` | - |
| مشغل SRE | غير معيّن؛ يشغله مؤقتاً: مالك المشروع / مالك المنصة | `operator`, `monitor` | - |
| مراجع الجودة | غير معيّن؛ يشغله مؤقتاً: مالك المشروع / مالك المنصة | `auditor` | - |

## مصفوفة القرارات

| القرار | A | R | C | I | السجل |
|---|---|---|---|---|---|
| الميثاق والنطاق (docs/02 §1–§6) | **مالك المشروع / مالك المنصة** | مالك المنتج | مدير البرنامج, مسؤول الأمن | المنفذ (وكيل التنفيذ) | roadmap/decisions/ |
| طلب تغيير خارطة الطريق وتصحيح التبعيات (CR) | **مالك المشروع / مالك المنصة** | مدير البرنامج | مالك المنتج, المنفذ (وكيل التنفيذ) | مراجع الجودة | roadmap/DEPENDENCY_CORRECTIONS.md, roadmap/active_changes.yaml |
| بدء عنصر عمل (READY -> IN_PROGRESS) | **مدير البرنامج** | المنفذ (وكيل التنفيذ) | مالك المنتج | مالك المشروع / مالك المنصة | roadmap/active_changes.yaml status_updates |
| إغلاق عنصر عمل (DONE) | **مالك المشروع / مالك المنصة** | مراجع الجودة | مراجع مستقل | المنفذ (وكيل التنفيذ), مدير البرنامج | roadmap/active_changes.yaml (evidence, percent 100); a PR, green CI or a self-review alone is not enough |
| الدمج في main | **مالك المشروع / مالك المنصة** | المنفذ (وكيل التنفيذ) | مراجع الجودة | مدير البرنامج | §15.2 audit comment on the exact HEAD; all required checks green; no open security finding — the owner delegated the merge act to the implementing agent under directive v5.0 §15.4 conditions; the owner stays accountable and can revoke the delegation |
| تغيير الفحوص الإلزامية (إضافة/إزالة) | **مالك المشروع / مالك المنصة** | مشغل SRE | مراجع الجودة, مسؤول الأمن | المنفذ (وكيل التنفيذ) | roadmap/decisions/; a removal or weakening needs an explicit owner decision |
| المراجعة المستقلة لعمل مؤثر | **مراجع الجودة** | مراجع مستقل | المنفذ (وكيل التنفيذ) | مالك المشروع / مالك المنصة | review file in the PR, with classification self_review_by_implementing_agent | independent_agent_review | independent_human_review |
| نتيجة أمنية (code/secret scanning) أو استثناء أمني | **مسؤول الأمن** | المنفذ (وكيل التنفيذ) | مالك المشروع / مالك المنصة | مراجع الجودة | alert resolution with reason; no merge while a finding is open |
| اعتماد كتابة على معدات OT | **مالك الموقع (OT)** | مالك الموقع (OT), مسؤول الأمن | مشغل SRE | مالك المشروع / مالك المنصة | approval record: 2 approvals, each of roles site_owner and safety_officer, requester cannot approve (src/uao/distributed/control.py OT_WRITE_APPROVERS) — no real PLC/OT write is authorised in this repository or its CI |
| الإصدار الإنتاجي | **مالك المشروع / مالك المنصة** | مشغل SRE | مسؤول الأمن, مراجع الجودة | مدير البرنامج | docs/05 §16 production gate; not authorised at present |
| استثناء الطوارئ من قاعدة Work ID | **مالك المشروع / مالك المنصة** | مشغل SRE | مسؤول الأمن | مدير البرنامج | roadmap/emergency_exceptions.yaml (UAO-P00-003 policy); link to a Work ID within 1 business day |
| الاستجابة للحوادث والإيقاف الطارئ | **مسؤول الأمن** | مشغل SRE | مالك المشروع / مالك المنصة | مدير البرنامج, مراجع الجودة | incident record; kill switch may be used by R or A without prior approval |

## مسارات التصعيد

| المعرف | المحفز | المسار | المهلة |
|---|---|---|---|
| E1 | blocker on a Work ID (dependency, missing decision, failing check not caused by the change) | المنفذ (وكيل التنفيذ) ← مدير البرنامج ← مالك المشروع / مالك المنصة | record the blocker in blocked_by at once; escalate to the next level after 1 business day without resolution |
| E2 | disagreement between implementer and reviewer | مراجع مستقل ← مراجع الجودة ← مالك المشروع / مالك المنصة | 2 business days per level; the change is not merged while the disagreement is open |
| E3 | security finding, leaked secret or suspected compromise | مسؤول الأمن ← مالك المشروع / مالك المنصة | immediately; contain first (revoke, rotate, stop), then inform the owner the same day |
| E4 | risk to people, equipment or production (OT) | مالك الموقع (OT) ← مسؤول الأمن ← مالك المشروع / مالك المنصة | immediately; stop the action (kill switch); no approval needed to stop, approval needed to resume |
| E5 | work without a Work ID discovered | مدير البرنامج ← مالك المشروع / مالك المنصة | stop the work; register or reject it within 1 business day |

## فصل المهام

- the author of a change is never its independent reviewer
- the requester of an approval cannot approve it (enforced in code)
- OT writes need two approvals from two different roles (enforced in code)
- a role held by the project owner until assigned is still a separate role: holding it is recorded, and the owner cannot be the independent reviewer of work the owner authored

## فجوات معلنة

الأدوار التالية بلا شاغل مسمى؛ لا تُخترع أسماء:

- مالك المنتج (غير معيّن؛ يشغله مؤقتاً: مالك المشروع / مالك المنصة)
- مدير البرنامج (غير معيّن؛ يشغله مؤقتاً: مالك المشروع / مالك المنصة)
- مراجع مستقل (**غير معيّن — لا يوجد بديل؛ القرار متوقف حتى التعيين**)
- مسؤول الأمن (غير معيّن؛ يشغله مؤقتاً: مالك المشروع / مالك المنصة)
- مالك الموقع (OT) (**غير معيّن — لا يوجد بديل؛ القرار متوقف حتى التعيين**)
- مشغل SRE (غير معيّن؛ يشغله مؤقتاً: مالك المشروع / مالك المنصة)
- مراجع الجودة (غير معيّن؛ يشغله مؤقتاً: مالك المشروع / مالك المنصة)

## أسئلة مفتوحة للمالك

- **Q1**: Which personal account holds the project owner role? GOVERNANCE.md and .github/CODEOWNERS name @uooouy, which is also the account the implementing agent commits from; EXECUTION_STATUS.md records xuuux-voox as the owner's account. ouuuv is an organization, not a person. — الأثر: if @uooouy is both owner and implementer, an approval from @uooouy cannot count as separation of duties; CODEOWNERS review by @uooouy is not independent
