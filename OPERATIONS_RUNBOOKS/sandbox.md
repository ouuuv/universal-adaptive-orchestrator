# دليل تشغيل: صندوق العزل (sandbox) واختبار المستورد

النطاق: ADR-0021. مُختبر على Linux مع bubblewrap (`tests/security/test_sandbox.py`)، محلياً وفي CI.

## المتطلبات
```bash
sudo apt-get install -y bubblewrap
# على Ubuntu 24.04 تقيّد AppArmor مساحات الأسماء لغير الجذر:
sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
bwrap --unshare-all --ro-bind / / true && echo OK     # تحقق
```
إن فشل الأمر الأخير فإن الصندوق **يرفض التشغيل** (fail closed) ويُرجع `SandboxUnavailable`.

## السلوك
- بلا شبكة، `/tmp` خاص، ربط للقراءة فقط لمسارات النظام والمفسّر فقط، `/work` خاص قابل للكتابة، بيئة فارغة.
- حدود: CPU، الذاكرة (AS)، حجم الملفات، عدد الملفات المفتوحة، مهلة زمنية تقتل مجموعة العمليات.
- **غير مغطى:** seccomp و`RLIMIT_NPROC`. لا تشغّل شيفرة عدائية معروفة بهذا الصندوق وحده؛ استخدم VM/gVisor (غير مُختبر).

## موصلات process
- `uao worker` يفعّل `UAO_PROCESS_SANDBOX=1` افتراضياً. أي manifest يطلب شبكة (`permissions.network` غير `deny`/`none`)
  يُرفض بـ `SECURITY_BLOCK`؛ انقله إلى موصل HTTP عبر حارس الخروج.
- `UAO_SANDBOX_ALLOW_WEAK=1` يسمح بالتشغيل بالحدود فقط عند غياب bubblewrap — للتطوير فقط؛ يظهر `isolation: weak`
  في provenance. **لا تستخدمه في بيئة مشتركة.**

## اختبار مستورد في العزل
```bash
curl -X POST -H 'content-type: application/json' \
  -d '{"operation":"run","input":{},"actor":"security-reviewer"}' \
  http://127.0.0.1:8000/api/imports/imp_XXXX/test
```
يتطلب الحالة INSPECTED. النجاح ينقل إلى TESTED؛ الفشل يُبقي الحالة ويُسجَّل في التدقيق.

## أعطال شائعة
| العرض | السبب | الإجراء |
|---|---|---|
| `SandboxUnavailable` | bubblewrap غير مثبت أو userns مقيدة | ثبّت/فعّل كما أعلاه |
| `killed_by_signal: 9` | تجاوز الذاكرة/الوقت | راجع `resource_limits` في manifest |
| `SECURITY_BLOCK` network | manifest يطلب شبكة | استخدم موصل HTTP |
