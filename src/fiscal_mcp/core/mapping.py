"""Declarative mapping engine, ported from l10n_ar_fiscal_ws.

The source is a dict shaped like the record the mapping was written for, and the
providers are the functions the record would offer. Used both ways: a source
gives the payload to send, an answer gives the values to read back.
"""

from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from .conditions import evaluate, matches_domain
from .registry import Mapping

Providers = dict[str, Callable[[dict[str, Any]], Any]]


def read_path(source: Any, path: str | None) -> Any:
    """Read a dotted path over a dict or a web service answer.

    Accepts an index at the end of a part, as in FECAEDetResponse[0].
    """
    value = source
    for part in (path or "").split("."):
        index = None
        if part.endswith("]") and "[" in part:
            part, _sep, raw_index = part[:-1].partition("[")
            index = int(raw_index)
        value = value.get(part) if isinstance(value, dict) else getattr(value, part, None)
        if index is not None and value:
            value = value[index]
        if value is None or value is False:
            return value
    return value


def format_value(fmt: str, value: Any) -> Any:
    if fmt == "bool_sn":
        return "S" if value else "N"
    if value is None or value is False:
        return None
    if fmt == "raw":
        return value
    if fmt == "date_in":
        return datetime.strptime(str(value), "%Y%m%d").date()
    if fmt == "int":
        return int(value)
    if fmt == "float2":
        return f"{float(value):.2f}"
    if fmt == "float6":
        return f"{float(value):.6f}"
    if fmt == "date":
        if isinstance(value, str):
            return value
        if isinstance(value, (date, datetime)):
            return value.strftime("%Y%m%d")
        raise ValueError(f"Expected a date, got {value!r}")
    return str(value)


class _Builder:
    def __init__(self, mapping: Mapping, extra: dict[str, Any], providers: Providers):
        self.mapping = mapping
        self.extra = extra
        self.providers = providers

    def lines(self, lines: list[dict[str, Any]], source: Any) -> dict[str, Any]:
        values = {}
        for line in lines:
            if not self.applies(line, source):
                continue
            value = self.value(line, source)
            if value is not None:
                values[line["name"]] = value
        return values

    def applies(self, line: dict[str, Any], source: Any) -> bool:
        domain = line.get("condition_domain")
        if domain and not matches_domain(source, domain):
            return False
        condition = line.get("condition")
        if condition:
            names = {"record": source, "today": date.today(), "extra": self.extra}
            result = evaluate(condition, names)
            if not isinstance(result, bool):
                raise ValueError(f"The condition of the line {line['name']} must return true or false")
            return result
        return True

    def value(self, line: dict[str, Any], source: Any) -> Any:
        kind = line["source"]
        fmt = line.get("format", "str")
        if kind == "child":
            return self.child(line, source)
        if kind == "fixed":
            return format_value(fmt, line.get("value"))
        if kind == "provider":
            return format_value(fmt, self.provider(line["value"], line["name"]))
        if kind == "extra":
            return format_value(fmt, read_path(self.extra, line.get("value")))
        return format_value(fmt, read_path(source, line.get("value")))

    def child(self, line: dict[str, Any], source: Any) -> Any:
        """Nested structure: one dict, or a list of dicts when it repeats."""
        children = line.get("children", [])
        repeat = line.get("repeat_provider")
        if not repeat:
            values = self.lines(children, source) or None
            return [values] if values and line.get("is_list") else values
        items = self.provider(repeat, line["name"])
        if not items:
            return None
        return [self.lines(children, item) for item in items]

    def provider(self, name: str, line_name: str) -> Any:
        """Call a provider; what follows the first dot is read over its result."""
        provider_name, _dot, path = name.partition(".")
        provider = self.providers.get(provider_name)
        if provider is None:
            raise ValueError(
                f"The line {line_name} of {self.mapping.code} asks for the provider "
                f"'{provider_name}', which does not exist"
            )
        result = provider(self.extra)
        return read_path(result, path) if path else result


def build(
    mapping: Mapping,
    source: Any,
    extra: dict[str, Any] | None = None,
    providers: Providers | None = None,
) -> dict[str, Any]:
    """Values built from the lines of a mapping."""
    return _Builder(mapping, extra or {}, providers or {}).lines(mapping.lines, source)
