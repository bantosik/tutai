#!/usr/bin/osascript -l JavaScript
// hud.js <seconds> <title> [text]: a floating panel at the top right of the
// screen. It takes no focus and needs no notification permission, which
// `osascript display notification` does, failing silently without it.
ObjC.import('Cocoa');

function run([seconds, title, text]) {
    const app = $.NSApplication.sharedApplication;
    app.setActivationPolicy($.NSApplicationActivationPolicyAccessory);
    const width = 420, pad = 16;

    const inner = width - 2 * pad;
    const make = (s, font) => {
        const label = $.NSTextField.wrappingLabelWithString($(s));
        label.font = font;
        label.selectable = false;
        label.frame = $.NSMakeRect(pad, 0, inner,
            label.cell.cellSizeForBounds($.NSMakeRect(0, 0, inner, 10000)).height);
        return label;
    };
    const labels = [make(title, $.NSFont.boldSystemFontOfSize(13))];
    if (text) {
        labels.push(make(text.length > 900 ? text.slice(0, 900) + '…' : text,
            $.NSFont.systemFontOfSize(13)));
    }
    const gap = 6;
    const height = labels.reduce((h, l) => h + l.frame.size.height, 0)
        + gap * (labels.length - 1) + 2 * pad;
    let y = height - pad;
    for (const l of labels) {
        y -= l.frame.size.height;
        l.setFrameOrigin($.NSMakePoint(pad, y));
        y -= gap;
    }

    const area = $.NSScreen.mainScreen.visibleFrame;
    const panel = $.NSPanel.alloc.initWithContentRectStyleMaskBackingDefer(
        $.NSMakeRect(area.origin.x + area.size.width - width - 16,
            area.origin.y + area.size.height - height - 16, width, height),
        $.NSWindowStyleMaskNonactivatingPanel, $.NSBackingStoreBuffered, false);
    panel.level = $.NSStatusWindowLevel;
    panel.collectionBehavior = $.NSWindowCollectionBehaviorCanJoinAllSpaces
        | $.NSWindowCollectionBehaviorFullScreenAuxiliary;
    panel.ignoresMouseEvents = true;
    panel.opaque = false;
    panel.backgroundColor = $.NSColor.clearColor;

    const back = $.NSVisualEffectView.alloc.initWithFrame($.NSMakeRect(0, 0, width, height));
    back.material = $.NSVisualEffectMaterialPopover;
    back.state = $.NSVisualEffectStateActive;
    back.wantsLayer = true;
    back.layer.cornerRadius = 12;
    back.layer.masksToBounds = true;
    labels.forEach(l => back.addSubview(l));
    panel.contentView = back;
    panel.orderFrontRegardless;
    $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(Number(seconds)));
}
