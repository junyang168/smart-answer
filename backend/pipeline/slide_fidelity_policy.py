"""Deterministic formatting tolerance; original fidelity verdicts stay immutable."""
import re
import unicodedata


def punctuation_width_findings_only(issues):
    """Conservatively accept a width-only report; all other words require review."""
    if not isinstance(issues, list) or not issues or not all(isinstance(i, str) for i in issues):
        return False
    for issue in issues:
        text = unicodedata.normalize("NFKC", issue).strip().lower()
        if not re.search(r"全形|半形|全角|半角|full[- ]?width|half[- ]?width", text):
            return False
        if not re.search(r"標點|标点|冒號|逗號|句號|punctuation|colon|comma", text):
            return False
        tokens = (
            r"標點符號|標點|标点符号|标点|冒號|逗號|句號|分號|問號|驚嘆號|"
            r"全形|半形|全角|半角|誤提取為|被擷取為|被轉為|轉為|混用|與|及|和|僅|部分|差異|"
            r"full[- ]?width|half[- ]?width|punctuation|colon|comma|instead of|only|and|"
            r"[\s,、.:;。]"
        )
        if re.sub(tokens, "", text):
            return False
    return True


def punctuation_width_only(severity, issues):
    return severity == "minor" and punctuation_width_findings_only(issues)
