"""Markdown → a printable A4 PDF, with what macOS already ships.

Core Text lays the text out and Quartz writes the PDF, so this needs no
browser, no LaTeX and no pandoc on the machine. Both are safe off the main
thread, which matters: a workflow runs on a worker, and the obvious
alternative — HTML through AppKit — is main-thread only.

Covers what a generated note contains: headings, paragraphs, lists,
emphasis, code, quotes, rules, links. Anything else (tables, images,
HTML) comes out as its plain text rather than being dropped.
"""

from __future__ import annotations

import re
from typing import Any

PAGE_W, PAGE_H = 595.28, 841.89  # A4 in points
MARGIN = 62.0
BODY = 11.0
_HEADING = {"h1": 20.0, "h2": 15.0, "h3": 12.5}

_FRONTMATTER = re.compile(r"\A---[ \t]*\n.*?\n---[ \t]*\n", re.DOTALL)


class _Builder:
    """Accumulates styled paragraphs into one attributed string."""

    def __init__(self) -> None:
        from Foundation import NSMutableAttributedString  # pyright: ignore[reportAttributeAccessIssue]

        self.out = NSMutableAttributedString.alloc().init()

    def font(self, size: float, bold: bool = False, italic: bool = False,
             mono: bool = False) -> Any:
        from AppKit import NSFont  # pyright: ignore[reportAttributeAccessIssue]

        if mono:
            return NSFont.fontWithName_size_("Menlo-Regular", size * 0.88)
        style = ("Bold" if bold else "") + ("Italic" if italic else "")
        name = "HelveticaNeue" + (f"-{style}" if style else "")
        return NSFont.fontWithName_size_(name, size) or NSFont.systemFontOfSize_(size)

    def add(self, text: str, font: Any, para: Any, grey: float = 0.0) -> None:
        from AppKit import NSColor  # pyright: ignore[reportAttributeAccessIssue]
        from CoreText import (  # pyright: ignore[reportAttributeAccessIssue]
            kCTFontAttributeName,  # pyright: ignore[reportAttributeAccessIssue]
            kCTForegroundColorAttributeName,  # pyright: ignore[reportAttributeAccessIssue]
            kCTParagraphStyleAttributeName,  # pyright: ignore[reportAttributeAccessIssue]
        )
        from Foundation import NSAttributedString  # pyright: ignore[reportAttributeAccessIssue]

        self.out.appendAttributedString_(
            NSAttributedString.alloc().initWithString_attributes_(text, {
                kCTFontAttributeName: font,
                kCTParagraphStyleAttributeName: para,
                kCTForegroundColorAttributeName:
                    NSColor.colorWithWhite_alpha_(grey, 1.0).CGColor(),
            }))


def _para(*, before: float = 0.0, after: float = 6.0, indent: float = 0.0,
          hang: float = 0.0) -> Any:
    from AppKit import NSMutableParagraphStyle, NSTextTab  # pyright: ignore[reportAttributeAccessIssue]

    p = NSMutableParagraphStyle.alloc().init()
    p.setParagraphSpacingBefore_(before)
    p.setParagraphSpacing_(after)
    p.setLineSpacing_(2.5)
    p.setFirstLineHeadIndent_(indent)
    p.setHeadIndent_(indent + hang)
    if hang:
        # The bullet is followed by a tab; this is where the tab lands.
        p.setTabStops_([NSTextTab.alloc().initWithTextAlignment_location_options_(
            0, indent + hang, {})])
    return p


def _inline(b: _Builder, token: Any, para: Any, size: float, *,
            bold: bool = False, grey: float = 0.0) -> None:
    strong, em = int(bold), 0
    href = ""
    for t in token.children or []:
        if t.type == "strong_open":
            strong += 1
        elif t.type == "strong_close":
            strong -= 1
        elif t.type == "em_open":
            em += 1
        elif t.type == "em_close":
            em -= 1
        elif t.type == "link_open":
            href = str(t.attrGet("href") or "")
        elif t.type == "link_close":
            # Paper cannot be clicked, so the address is printed.
            if href:
                b.add(f" ({href})", b.font(size), para, 0.4)
            href = ""
        elif t.type in ("softbreak", "hardbreak"):
            # U+2028 breaks the line without starting a new paragraph.
            b.add(" " if t.type == "softbreak" else " ", b.font(size), para, grey)
        elif t.content:
            b.add(t.content,
                  b.font(size, bool(strong), bool(em), mono=t.type == "code_inline"),
                  para, grey)


def _attributed(markdown: str) -> Any:
    from markdown_it import MarkdownIt

    b = _Builder()
    tokens = MarkdownIt("commonmark").parse(_FRONTMATTER.sub("", markdown))
    lists: list[int | None] = []  # per open list: next number, or None for bullets
    marker = ""
    heading = ""
    quote = 0

    for t in tokens:
        if t.type in ("bullet_list_open", "ordered_list_open"):
            lists.append(int(t.attrGet("start") or 1) if t.type[0] == "o" else None)
        elif t.type in ("bullet_list_close", "ordered_list_close"):
            lists.pop()
        elif t.type == "list_item_open":
            number = lists[-1]
            marker = "•" if number is None else f"{number}."
            if number is not None:
                lists[-1] = number + 1
        elif t.type == "heading_open":
            heading = t.tag
        elif t.type == "heading_close":
            heading = ""
        elif t.type == "blockquote_open":
            quote += 1
        elif t.type == "blockquote_close":
            quote -= 1
        elif t.type == "inline":
            if heading:
                size = _HEADING.get(heading, BODY)
                para = _para(before=0 if b.out.length() == 0 else size * 0.7, after=size * 0.4)
                _inline(b, t, para, size, bold=True)
            elif lists:
                para = _para(after=3.0, indent=18.0 * (len(lists) - 1), hang=18.0)
                # A second paragraph of one item has no marker of its own.
                b.add(f"{marker}\t", b.font(BODY), para)
                marker = ""
                _inline(b, t, para, BODY)
            else:
                para = _para(after=8.0, indent=18.0 * quote)
                _inline(b, t, para, BODY, grey=0.35 if quote else 0.0)
            b.add("\n", b.font(BODY), para)
        elif t.type in ("fence", "code_block", "html_block"):
            code = t.content.rstrip("\n").replace("\n", " ")
            b.add(code + "\n", b.font(BODY, mono=True), _para(after=8.0, indent=12.0))
        elif t.type == "hr":
            b.add("─" * 24 + "\n", b.font(BODY), _para(before=4.0, after=8.0), 0.7)
    return b.out


def render_pdf(markdown: str) -> bytes:
    """The whole document as PDF bytes. Raises if a page cannot be laid out."""
    import objc
    import Quartz as Q
    from CoreText import (  # pyright: ignore[reportAttributeAccessIssue]
        CTFrameDraw,  # pyright: ignore[reportAttributeAccessIssue]
        CTFrameGetVisibleStringRange,  # pyright: ignore[reportAttributeAccessIssue]
        CTFramesetterCreateFrame,  # pyright: ignore[reportAttributeAccessIssue]
        CTFramesetterCreateWithAttributedString,  # pyright: ignore[reportAttributeAccessIssue]
        CTLineCreateWithAttributedString,  # pyright: ignore[reportAttributeAccessIssue]
        CTLineDraw,  # pyright: ignore[reportAttributeAccessIssue]
    )
    from Foundation import NSMutableData  # pyright: ignore[reportAttributeAccessIssue]

    q: Any = Q  # generated bindings; see [tool.pyright] in pyproject.toml
    with objc.autorelease_pool():
        text = _attributed(markdown)
        setter = CTFramesetterCreateWithAttributedString(text)
        path = q.CGPathCreateWithRect(
            q.CGRectMake(MARGIN, MARGIN, PAGE_W - 2 * MARGIN, PAGE_H - 2 * MARGIN), None)

        # Laid out before drawing, so the footer can say "of how many".
        frames, start = [], 0
        while start < text.length():
            frame = CTFramesetterCreateFrame(setter, (start, 0), path, None)
            shown = CTFrameGetVisibleStringRange(frame)[1]
            if shown <= 0:
                raise RuntimeError(f"no text fits on page {len(frames) + 1}")
            frames.append(frame)
            start += shown

        data = NSMutableData.data()
        ctx = q.CGPDFContextCreate(
            q.CGDataConsumerCreateWithCFData(data), q.CGRectMake(0, 0, PAGE_W, PAGE_H), None)
        for n, frame in enumerate(frames, 1):
            q.CGPDFContextBeginPage(ctx, None)
            CTFrameDraw(frame, ctx)
            if len(frames) > 1:
                foot = _Builder()
                foot.add(f"{n} / {len(frames)}", foot.font(8.5), _para(), 0.5)
                q.CGContextSetTextPosition(ctx, PAGE_W / 2 - 10, MARGIN / 2)
                CTLineDraw(CTLineCreateWithAttributedString(foot.out), ctx)
            q.CGPDFContextEndPage(ctx)
        q.CGPDFContextClose(ctx)
        return bytes(data)
