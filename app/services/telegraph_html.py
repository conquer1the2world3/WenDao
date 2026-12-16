import re
from html.parser import HTMLParser
from typing import Callable, List, Optional


_SKIP_TAGS = {
    "script", "style", "svg", "iframe", "video", "audio", "noscript",
    "form", "button", "input", "select", "textarea", "canvas", "template",
    "object", "embed", "map", "source",
}

_INLINE_TAGS = {
    "b": "b",
    "strong": "b",
    "i": "i",
    "em": "i",
    "code": "code",
    "u": "u",
    "s": "s",
    "del": "s",
    "strike": "s",
}

_HEADING_TAGS = {"h1": "h3", "h2": "h3", "h3": "h4", "h4": "h4", "h5": "h4", "h6": "h4"}

_TRANSPARENT_BLOCK_TAGS = {
    "div", "section", "article", "main", "header", "footer", "aside", "nav",
    "table", "thead", "tbody", "tfoot", "tr", "td", "th",
    "dl", "dt", "dd", "center", "body", "html",
}

_TEXT_CONTAINER_KINDS = {"p", "heading", "li", "figcaption", "quote"}


def _clean_inline(nodes: list) -> list:
    cleaned: list = []
    for node in nodes:
        if isinstance(node, str):
            text = re.sub(r"\s+", " ", node)
            if not text:
                continue
            if cleaned and isinstance(cleaned[-1], str):
                cleaned[-1] += text
            else:
                cleaned.append(text)
            continue
        children = node.get("children")
        if children is not None:
            node["children"] = _clean_inline(children)
        cleaned.append(node)
    if cleaned and isinstance(cleaned[0], str):
        cleaned[0] = cleaned[0].lstrip()
    if cleaned and isinstance(cleaned[-1], str):
        cleaned[-1] = cleaned[-1].rstrip()
    return [n for n in cleaned if not (isinstance(n, str) and not n)]


def nodes_have_img(nodes: list) -> bool:
    """Recursively check whether a Telegraph node tree already contains any <img> node."""
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        if node.get("tag") == "img":
            return True
        children = node.get("children")
        if isinstance(children, list) and nodes_have_img(children):
            return True
    return False


def collect_img_srcs(nodes: list) -> List[str]:
    """Recursively collect all <img src> values in a Telegraph node tree."""
    srcs: List[str] = []
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        if node.get("tag") == "img":
            src = (node.get("attrs") or {}).get("src")
            if src:
                srcs.append(src)
        children = node.get("children")
        if isinstance(children, list):
            srcs.extend(collect_img_srcs(children))
    return srcs


def rewrite_node_img_srcs(nodes: list, rewriter: Callable[[str], Optional[str]]) -> list:
    """Recursively rewrite <img src> attributes in-place; drops img nodes if rewriter returns empty/None."""
    result: list = []
    for node in nodes or []:
        if not isinstance(node, dict):
            result.append(node)
            continue
        if node.get("tag") == "img":
            attrs = dict(node.get("attrs") or {})
            src = attrs.get("src") or ""
            new_src = rewriter(src)
            if not new_src:
                continue
            attrs["src"] = new_src
            node = {**node, "attrs": attrs}
            result.append(node)
            continue
        children = node.get("children")
        if isinstance(children, list):
            new_children = rewrite_node_img_srcs(children, rewriter)
            if node.get("tag") == "figure" and not new_children:
                continue
            node = {**node, "children": new_children}
        result.append(node)
    return result


class _TelegraphHTMLParser(HTMLParser):
    def __init__(self, text_limit: Optional[int] = None):
        super().__init__(convert_charrefs=True)
        self.out: list = []
        self.stack: List[dict] = [{"kind": "root", "tag": "root", "node": None}]
        self.inline: list = []
        self.inline_stack: List[dict] = []
        self.skip_depth = 0
        self.pre_text: list = []
        self.text_limit = text_limit
        self.text_used = 0

    def _current(self) -> dict:
        return self.stack[-1]

    def _inline_target(self) -> list:
        if self.inline_stack:
            return self.inline_stack[-1]["children"]
        return self.inline

    def _limit_reached(self) -> bool:
        return self.text_limit is not None and self.text_used >= self.text_limit

    def _take_text(self, text: str) -> str:
        if self.text_limit is None:
            self.text_used += len(text)
            return text
        remaining = self.text_limit - self.text_used
        if remaining <= 0:
            return ""
        clipped = text[:remaining]
        self.text_used += len(clipped)
        return clipped

    def _append_block(self, node: dict) -> None:
        for frame in reversed(self.stack):
            kind = frame["kind"]
            if kind in ("figure", "quote", "li", "list"):
                frame["node"]["children"].append(node)
                return
            if kind == "root":
                self.out.append(node)
                return

    def _flush_inline(self) -> None:
        # Close any unclosed inline formatting tags so partial text isn't stranded
        while self.inline_stack:
            node = self.inline_stack.pop()
            if node.get("tag") == "a" and not node.get("children"):
                continue
            if node.get("children"):
                self._inline_target().append(node)
        if not self.inline:
            return
        children = _clean_inline(self.inline)
        self.inline = []
        if not children:
            return
        frame = self._current()
        kind = frame["kind"]
        if kind in _TEXT_CONTAINER_KINDS:
            frame["node"]["children"].extend(children)
            return
        if kind == "figure":
            self._append_block({"tag": "p", "children": children})
            return
        self._append_block({"tag": "p", "children": children})

    def _start_block(self, tag: str) -> None:
        self._flush_inline()
        if tag in _TRANSPARENT_BLOCK_TAGS:
            self.stack.append({"kind": "transparent", "tag": tag, "node": None})
            return
        if tag in ("ul", "ol"):
            self.stack.append({"kind": "list", "tag": tag, "node": {"tag": tag, "children": []}})
            return
        if tag == "li":
            self.stack.append({"kind": "li", "tag": tag, "node": {"tag": "li", "children": []}})
            return
        if tag in _HEADING_TAGS:
            self.stack.append({"kind": "heading", "tag": tag, "node": {"tag": _HEADING_TAGS[tag], "children": []}})
            return
        if tag == "p":
            self.stack.append({"kind": "p", "tag": tag, "node": {"tag": "p", "children": []}})
            return
        if tag == "blockquote":
            self.stack.append({"kind": "quote", "tag": tag, "node": {"tag": "blockquote", "children": []}})
            return
        if tag == "pre":
            self.stack.append({"kind": "pre", "tag": tag, "node": {"tag": "pre", "children": []}})
            self.pre_text = []
            return
        if tag == "figure":
            self.stack.append({"kind": "figure", "tag": tag, "node": {"tag": "figure", "children": []}})
            return
        if tag == "figcaption":
            self.stack.append({"kind": "figcaption", "tag": tag, "node": {"tag": "figcaption", "children": []}})
            return
        self.stack.append({"kind": "transparent", "tag": tag, "node": None})

    def _end_block(self, tag: str) -> None:
        target_index = None
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index]["tag"] == tag:
                target_index = index
                break
        if target_index is None:
            return
        while len(self.stack) - 1 > target_index:
            self._close_frame()
        self._close_frame()

    def _close_frame(self) -> None:
        frame = self.stack[-1]
        kind = frame["kind"]
        if kind == "pre":
            self.stack.pop()
            text = "".join(self.pre_text)
            self.pre_text = []
            if text.strip():
                self._append_block({"tag": "pre", "children": [text.rstrip()]})
            return
        self._flush_inline()
        self.stack.pop()
        if kind == "transparent" or kind == "root":
            return
        node = frame["node"]
        if not node.get("children"):
            return
        self._append_block(node)

    def _handle_img(self, attrs: list) -> None:
        # Stop emitting images once text_limit has been reached so truncated articles
        # never pile orphan images from later sections at the bottom.
        if self._limit_reached():
            return
        attrs_map = {key.lower(): (value or "") for key, value in attrs}
        src = (
            attrs_map.get("src")
            or attrs_map.get("data-src")
            or attrs_map.get("data-original")
            or attrs_map.get("data-lazy-src")
            or ""
        ).strip()
        if not src.lower().startswith(("http://", "https://")):
            return
        self._flush_inline()
        img_node = {"tag": "img", "attrs": {"src": src}}
        frame = self._current()
        if frame["kind"] == "figure":
            frame["node"]["children"].append(img_node)
            return

        # Telegraph rejects <img> nested inside <p>/<h3>/<blockquote> and hoists them
        # out of order to the end of the page. Split the enclosing text container so
        # the image is emitted as a standalone <figure> right between before/after text.
        if frame["kind"] in ("p", "heading", "quote", "figcaption"):
            saved_kind = frame["kind"]
            saved_tag = frame["tag"]
            saved_node_tag = frame["node"]["tag"]
            if frame["node"].get("children"):
                completed = frame["node"]
                self.stack.pop()
                self._append_block(completed)
                self._append_block({"tag": "figure", "children": [img_node]})
                self.stack.append({
                    "kind": saved_kind,
                    "tag": saved_tag,
                    "node": {"tag": saved_node_tag, "children": []},
                })
                return
            self.stack.pop()
            self._append_block({"tag": "figure", "children": [img_node]})
            self.stack.append({
                "kind": saved_kind,
                "tag": saved_tag,
                "node": {"tag": saved_node_tag, "children": []},
            })
            return

        if frame["kind"] == "li":
            self._append_block({"tag": "figure", "children": [img_node]})
            return

        self._append_block(img_node)

    def handle_starttag(self, tag: str, attrs: list) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag == "br":
            self._flush_inline()
            return
        if tag == "img":
            self._handle_img(attrs)
            return
        if tag == "hr":
            self._flush_inline()
            self._append_block({"tag": "hr"})
            return
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if href.lower().startswith(("http://", "https://")):
                self.inline_stack.append({"tag": "a", "attrs": {"href": href}, "children": []})
            return
        if tag in _INLINE_TAGS:
            self.inline_stack.append({"tag": _INLINE_TAGS[tag], "children": []})
            return
        self._start_block(tag)

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() in ("img", "br", "hr"):
            return
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth:
            return
        if tag in _INLINE_TAGS or tag == "a":
            if self.inline_stack:
                node = self.inline_stack.pop()
                if node.get("tag") == "a" and not node.get("children"):
                    return
                self._inline_target().append(node)
            return
        if tag in ("img", "br", "hr"):
            return
        self._end_block(tag)

    def handle_data(self, data: str) -> None:
        if self.skip_depth or not data:
            return
        if self._current()["kind"] == "pre":
            text = self._take_text(data)
            if text:
                self.pre_text.append(text)
            return
        text = self._take_text(data)
        if not text:
            return
        self._inline_target().append(text)

    def close(self) -> None:
        super().close()
        while len(self.stack) > 1:
            self._close_frame()
        self._flush_inline()


def html_to_telegraph_nodes(html: str, text_limit: Optional[int] = None) -> list:
    if not html:
        return []
    parser = _TelegraphHTMLParser(text_limit=text_limit)
    parser.feed(html)
    parser.close()
    return [node for node in parser.out if node.get("tag") != "p" or node.get("children")]
