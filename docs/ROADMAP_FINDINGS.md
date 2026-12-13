# Roadmap findings

The shipped `roadmap/ROADMAP.csv` (119 work items, all `NOT_STARTED`) contains
three dependency cycles. The work-registry validator (`uao roadmap validate`)
reports them rather than silently accepting the registry.

## Cycle 1 and 2 — P04 / P08

| Work ID | Title | Declared dependencies |
|---|---|---|
| UAO-P04-002 | تنفيذ غلاف تشغيل CLI/Process | UAO-P04-001, **UAO-P08-005** |
| UAO-P08-005 | تطبيق sandbox وحدود الموارد والشبكة | **UAO-P04-002**, UAO-P08-003 |
| UAO-P08-003 | تطبيق فحص سلسلة التوريد | **UAO-P04-009** |
| UAO-P04-009 | تنفيذ استيراد المجلدات والمشاريع | UAO-P04-001, **UAO-P08-003** |

`UAO-P04-002 → UAO-P08-005 → UAO-P04-002` is a direct cycle.
`UAO-P04-002 → UAO-P08-005 → UAO-P08-003 → UAO-P04-009 → UAO-P08-003` is a
second cycle through the supply-chain and folder-import items.

## Cycle 3 — P07 / P11

| Work ID | Title | Declared dependencies |
|---|---|---|
| UAO-P07-006 | تنفيذ حلقة التغذية الراجعة والتقييم | UAO-P07-004, **UAO-P11-009** |
| UAO-P11-009 | إعداد مجموعة تقييم للوكلاء والنماذج | **UAO-P07-006** |

`UAO-P07-006 → UAO-P11-009 → UAO-P07-006` is a direct cycle.

## Impact

A cycle means neither item can reach `READY` under the package's own rule that
dependencies must be complete. The registry validator surfaces this as a
blocking finding; the implementation does not "fix" the source data because the
package is the source of truth. A Change Request should break each cycle (for
example, make the sandbox a prerequisite of the process wrapper rather than a
dependent, and split the evaluation dataset from the feedback loop).
