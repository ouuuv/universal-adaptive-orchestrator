# Owner directive REV3 (master handoff), governance provisions

- **Date:** 2026-12-18, 09:08 (+03).
- **Source:** the owner's message to the implementing agent (operating `xuuux-voox`) in the execution session. This
  is the same channel and method as `2026-12-17_OWNER_DIRECTIVE_POST_a1c5ed7.md`. The sections that bear on
  governance are reproduced below as received (Arabic original). The rest of the directive covers the execution
  order and integrity rules and is not reproduced here.
- **Verification limit:** the repository cannot prove who wrote a session message. Like every earlier owner
  directive, this record is the agent's faithful transcription. It becomes evidence only through review of the PR
  that adds it.

## Text as received (excerpts)

```text
# 4. الصلاحيات والمسؤولية
أنت مفوض باتخاذ القرارات التقنية والهندسية اللازمة داخل نطاق المشروع.
الحساب `xuuux-voox` معتمد من مالك المشروع ليكون Repository Admin.

# 5. قاعدة العمل بين الهويتين
توجد هويتان أساسيتان:
- `uooouy`
- `xuuux-voox`
القاعدة الإلزامية:
| منفذ التغيير | المراجع المطلوب |
| uooouy | xuuux-voox |
| xuuux-voox | uooouy |
يجب تطبيق مراجعة مستقلة متبادلة على تغييرات المشروع.
الموافقة المطلوبة هي مراجعة GitHub رسمية عبر Review API بحالة: APPROVED
ويجب أن تكون المراجعة:
1. صادرة عن الحساب المقابل.
2. على رأس Pull Request الحالي.
3. غير مسحوبة أو dismissed.
4. غير مستبدلة بمراجعة أحدث من نوع CHANGES_REQUESTED.
5. مرتبطة بنفس SHA الذي يجري تقييمه.

## 7.6 CODEOWNERS
وجود الحسابين كمالكين بديلين لا يثبت وحده تطبيق التناوب.
يجب أن يفرض الفاحص الشرط التالي:
uooouy → xuuux-voox
xuuux-voox → uooouy
ويجب ألا يكون الفحص قابلاً للتجاوز عبر موافقة ذاتية أو مراجعة من حساب ثالث.

# 8. حماية الفرع الرئيسي
المتطلبات المستهدفة:
- منع الدفع المباشر إلى main.
- فرض Pull Requests.
- فرض مراجعة مستقلة واحدة على الأقل.
- طلب مراجعة Code Owner.
- إلغاء الموافقات القديمة عند تغير الكود.
- منع تجاوز الحماية في العمليات الاعتيادية.
- فرض CI.
- فرض CodeQL.
- فرض فحص Cross-Identity بعد إثبات عمله.
```

## What this record decides, and what it does not

| Register item (PR #57) | Effect of REV3 |
|---|---|
| OD-06: CODEOWNERS and required reviews | **Directed by REV3 §5, §7.6 and §8, not formally DECIDED.** REV3 directs that both accounts are implementer identities with mutual review, at least 1 required review, and code-owner review required. In the register (PR #57) OD-06 depends on OD-01, which is still open, and a DECIDED status needs a record from the confirmed owner. This record is an agent transcription that the repository cannot verify (see Verification limit), so OD-06 stays OPEN in the register until OD-01 is decided and the owner confirms. |
| OD-01: which account holds the owner role | **Still open.** REV3 says that `xuuux-voox` is *approved by the owner* as admin; it does not say that `xuuux-voox` *is* the owner. It also makes `xuuux-voox` the required reviewer for `uooouy`, which supersedes the sentence in `EXECUTION_STATUS.md` ("the account is the owner's and not an independent reviewer") for reviews made from 2026-12-18. |
| OD-02 .. OD-05, OD-07 .. OD-09 | Not decided by this record. |

## Limits that remain true

- Both accounts are operated by AI agents. Mutual review is review of one agent by another; it is the review
  REV3 §5 requires, but it is not independent human review and does not replace an owner decision.
- `ouuuv` is an Organization (`GET /orgs/ouuuv`, type `Organization`), not a person, and cannot submit reviews.
- Both accounts are admins, and either can change branch protection. This risk is outside what the code can
  control.
