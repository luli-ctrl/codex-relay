"""Local review hints and conservative eligibility checks for validated proposals."""
from collections import Counter
import re
import unicodedata


def _norm(text):
    return unicodedata.normalize("NFKC", text).strip().casefold()


def intent(text):
    """Hints for triage only. An intent label never authorizes a memory write."""
    s = _norm(text).rstrip("。.!！")
    if re.search(r"\?|吗|呢|能否|是否|可否|如何|怎么|为什么|要不要|可不可以|行不行|"
                 r"^(?:can|could|should|would|what|why|how)\b", s):
        return "question"
    if re.search(r"如果|假如|假设|比如|例如|举例|示例|建议|讨论|考虑|可能|也许|试试|"
                 r"我觉得|想法|要不|似乎|暂定|或许|不确定|未决定|"
                 r"\b(?:if|maybe|perhaps|suggest|consider|example|suppose)\b", s):
        return "discussion"
    if re.search(r"撤回|取消|作废|废弃|不再需要|不用了|不要了|算了|\b(?:cancel|retract|withdraw)\b", s):
        return "withdrawal"
    if re.search(r"改为|改用|改成|换成|切换到|纠正|更正|说错|之前不对|应该是|"
                 r"\b(?:instead|correction|change to|switch to)\b", s):
        return "correction"
    # Bounded assent plus a directive, including a reply to a quoted suggestion.
    # It may start a draft but never satisfies the auto-write grammar.
    if re.fullmatch(r"(?:(?:这个很好|这个可以|很好|没问题|就这样|好的?|可以|同意)[，,。！! ]*)?"
                    r"(?:做吧|你继续|继续做|开始吧|就按这个来|按这个(?:做|来|执行)|按你说的做|照这个做|往下做)", s):
        return "confirmation"
    if re.fullmatch(r"(?:我)?(?:同意|确认|好|好的|可以|行|对|就这样|继续|可以了|没问题|"
                    r"ok(?:ay)?|yes|agreed|approved)", s):
        return "confirmation"
    if re.search(r"必须|禁止|只允许|不要|不允许|仅限|不能|\b(?:must|never|forbid)\b", s):
        return "constraint"
    if re.search(r"采用|选用|设为|决定|确定|确认|就用|选择|\b(?:decided|choose|use)\b", s):
        return "decision"
    return "other"


def signals(data):
    return [dict(source=m["id"], intent=intent(m["text"]), quoted="selection" in m)
            for m in data["messages"] if m["role"] == "user" and m["text"].strip()]


def urgent(data):
    return any(item["intent"] in ("correction", "withdrawal", "constraint", "decision",
                                  "confirmation") for item in signals(data))


# Automatic changes require a standalone, named subject and one literal choice.
# Keep the grammar narrower than the vocabulary used for triage.
_ASSIGN = re.compile(r"([\w.-]{2,32}?)(必须采用|必须使用|采用|选用|设为|改为|改用|切换到)"
                     r" *([\w./+-]{1,48})[。!！.]?")
_UNCERTAIN = re.compile(r"不|没|暂|或者|还是|建议|想|应该|可以|能否|最好|也行|吧|好像|"
                        r"据说|听说|他说|有人|示例|假定|若|除非|是否|备选|原来|之前|曾经|"
                        r"原本|过去|以前|记得|已经|同时|然后|并且|再说|待定|确认一下|据称|号称|尝试|提议|担心|是否|打算|反对|禁止|拒绝|别|希望|考虑|"
                        r"\b(?:not|or|unless|might|could|should)\b")
_ACK = re.compile(r"(?:好|好的|收到|明白|了解|已记录|ok|got it)[。.!！]?")
_REPORT = re.compile(r"(?:已完成|已通过|已实现|已更新|已修复|已安装|测试通过|验证通过).{0,110}")


def assignment(text):
    s = _norm(text)
    match = _ASSIGN.fullmatch(s)
    if not match or _UNCERTAIN.search(s) or intent(s) not in ("correction", "constraint", "decision"):
        return None
    subject, verb, value = match.groups()
    if subject in ("这个", "那个", "这里", "那里", "方案", "我们", "建议", "这次", "以后", "之前的"):
        return None
    if re.search(r"采用|选用|改为|改用|必须|切换到|设为|换成|之后|后再|并|或|的话|为例", value):
        return None
    if not value.strip("./+-") or value in ("它", "这个", "那个", "原方案", "上一个"):
        return None
    return subject, "constraint" if verb.startswith("必须") else "decision"


def assess(data, operations):
    """Explain each edit. One unresolved item holds the whole batch for review."""
    old = {m["key"]: m for m in data["current"]}
    sources = {m["id"]: m for m in data["messages"]}
    used = Counter(op["source"] for op in operations)
    reasons, changes = [], []
    inputs = signals(data)
    if not operations:
        reasons.append("empty_plan")
    if not inputs:
        reasons.append("no_user_input")
    for m in sources.values():
        if m["id"] in used or not m["text"].strip():
            continue
        if m["role"] == "user":
            reasons.append("uncited_user:" + m["id"])
        elif not _ACK.fullmatch(_norm(m["text"])):
            reasons.append("uncited_assistant:" + m["id"])

    proposed = [assignment(op["value"]) for op in operations]
    counts = Counter(item[0] for item in proposed if item)
    for op, parsed in zip(operations, proposed):
        key = op["key"]
        prev = old.get(key)
        src = sources[op["source"]]
        text = src["text"].strip()
        issues = []
        if op["action"] == "DELETE":
            issues.append("deletion")
        if prev and prev["kind"] != op["kind"]:
            issues.append("kind_changed")
        if used[src["id"]] != 1:
            issues.append("shared_source")
        if "selection" in src:
            issues.append("quoted_context")
        if op["value"] != text:
            issues.append("not_verbatim")
        if "[REDACTED]" in text:
            issues.append("redacted")
        if src["role"] == "assistant":
            if (op["kind"] != "progress" or prev or not _REPORT.fullmatch(text)
                    or intent(text) in ("question", "discussion")):
                issues.append("check_report")
        else:
            label = intent(text)
            if label in ("question", "discussion", "confirmation", "withdrawal", "other"):
                issues.append(label)
            if not parsed or parsed[1] != op["kind"]:
                issues.append("unclear_assignment")
            else:
                subject = parsed[0]
                matches = [k for k, m in old.items() if subject in _norm(m["value"])]
                if counts[subject] > 1 or any(k != key for k in matches):
                    issues.append("possible_conflict")
                if prev and assignment(prev["value"]) != parsed:
                    issues.append("subject_changed")
                if label == "correction" and not prev:
                    issues.append("no_previous_key")
        changes.append(dict(key=key, action=op["action"], source=src["id"],
                            before=prev["value"] if prev else None, after=op["value"],
                            issues=issues))
    return dict(eligible=not reasons and not any(c["issues"] for c in changes),
                reasons=reasons, inputs=inputs, changes=changes)
