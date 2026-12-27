# encoding: utf-8
"""Compact Han reference grid for Glyphs 3."""
import math
import os
import re
import subprocess
import threading
import time
import unicodedata
from collections import defaultdict

import objc
from AppKit import (NSApp, NSButton, NSFont, NSImage, NSImageAbove,
                    NSImageScaleProportionallyUpOrDown, NSMakeRect, NSScrollView, NSSlider,
                    NSTextAlignmentCenter, NSTextField, NSView, NSViewWidthSizable,
                    NSViewHeightSizable, NSViewMaxYMargin, NSViewFrameDidChangeNotification)
from PyObjCTools.AppHelper import callAfter
from Foundation import NSNotificationCenter
from GlyphsApp import Glyphs, GSEditViewController, GSGlyph, UPDATEINTERFACE
from GlyphsApp.plugins import PalettePlugin

DATA_FILE = os.path.join(os.path.dirname(__file__), 'IVD_Sequences.txt')
CACHE_DIR = os.path.expanduser('~/Library/Caches/HanVariantReference')
SIZE_DEFAULTS_KEY = 'com.palf.HanVariantReference.gridSize'
MIN_GRID_SIZE = 40
MAX_GRID_SIZE = 156
DEFAULT_GRID_SIZE = 104
REGIONS = [('JP', 'j'), ('CN', 'g'), ('TW', 't'), ('HK', 'h'), ('KR', 'k')]
# GlyphWiki names JIS glyphs by edition and row/cell code (j78-3033, jx1-2004-4454)
# and registers them mostly for kanji whose form changed. Forms carried over
# unchanged: JIS83 -> JIS90 -> JIS97 -> JIS2000, so an edition without its own glyph
# falls back to the same form in a neighbouring edition. JIS78 has no fallback.
# JIS83 swapped these 22 pairs of code points and moved four kanji to row 84, so a
# JIS78 glyph sits at its partner's current code.
JIS78_SWAPS = ['鯵鰺', '鴬鶯', '蛎蠣', '撹攪', '竃竈', '潅灌', '諌諫', '頚頸', '砿礦', '蕊蘂', '靭靱',
               '賎賤', '壷壺', '砺礪', '梼檮', '涛濤', '迩邇', '蝿蠅', '桧檜', '侭儘', '薮藪', '篭籠']
JIS78_MOVED = ['尭堯', '槙槇', '遥遙', '瑶瑤']
JIS78_CODE_OF = {}
for _a, _b in JIS78_SWAPS:
    JIS78_CODE_OF[_a], JIS78_CODE_OF[_b] = _b, _a
for _new, _old in JIS78_MOVED:
    JIS78_CODE_OF[_old], JIS78_CODE_OF[_new] = _new, None
JIS83_ABSENT = {'凜', '熙'}  # added in JIS90
JIS0208 = ('euc_jp', 0x30)
JIS0213 = ('euc_jis_2004', 0x2E)
JIS_EDITIONS = [('JIS78', JIS0208, ('j78',)),
                ('JIS83', JIS0208, ('j83', 'j90', 'jx1-2000')),
                ('JIS90', JIS0208, ('j90', 'j83', 'jx1-2000')),
                ('JIS2000', JIS0213, ('jx1-2000', 'j90', 'j83')),
                ('JIS2004', JIS0213, ('jx1-2004', 'jx1-2000', 'j90', 'j83'))]
JIS_SUFFIXES = {'JIS78': 'jp78', 'JIS83': 'jp83', 'JIS90': 'jp90',
                'JIS2000': 'jp00', 'JIS2004': 'jp04'}


STRINGS = {
    'name': {'en': 'Han Variant Reference', 'ja': '漢字字形リファレンス', 'zh-Hans': '汉字字形参考', 'zh-Hant': '漢字字形參考', 'ko': '한자 자형 참고'},
    'regional': {'en': 'Regional forms', 'ja': '地域別字形', 'zh-Hans': '地区字形', 'zh-Hant': '地區字形', 'ko': '지역별 자형'},
    'slider': {'en': 'Grid size', 'ja': 'グリッドサイズ', 'zh-Hans': '网格大小', 'zh-Hant': '網格大小', 'ko': '격자 크기'},
    'insert': {'en': 'Double-click to insert %s', 'ja': 'ダブルクリックで %s を追加', 'zh-Hans': '双击插入 %s', 'zh-Hant': '按兩下插入 %s', 'ko': '두 번 클릭하여 %s 삽입'},
}

def tr(key):
    return Glyphs.localize(STRINGS[key])

def restored_grid_size(value):
    try:
        size = float(value)
    except (TypeError, ValueError):
        return DEFAULT_GRID_SIZE
    if not math.isfinite(size):
        return DEFAULT_GRID_SIZE
    return max(MIN_GRID_SIZE, min(MAX_GRID_SIZE, int(round(size))))

def load_ivd():
    result = defaultdict(list)
    with open(DATA_FILE, encoding='utf-8') as source:
        for line in source:
            line = line.split('#', 1)[0].strip()
            if line:
                sequence, collection, identifier = [part.strip() for part in line.split(';')]
                base, selector = [int(value, 16) for value in sequence.split()]
                result[base].append((selector, collection, identifier))
    return result


def glyphwiki_name(base, selector=None, region=None):
    stem = 'u%x' % base
    return '%s-u%x' % (stem, selector) if selector is not None else '%s-%s' % (stem, region)


def jis_code(char, encoding, first_row):
    """Return the main-plane JIS row/cell code of a kanji, as GlyphWiki spells it."""
    try:
        encoded = char.encode(encoding)
    except (UnicodeEncodeError, ValueError):
        return None
    if len(encoded) != 2 or encoded[0] < 0xA1:
        return None
    row, cell = encoded[0] & 0x7F, encoded[1] & 0x7F
    return '%02x%02x' % (row, cell) if row >= first_row else None


def jis_candidates(base):
    """List (label, GlyphWiki names in preference order) for each JIS edition that encodes base."""
    try:
        char = chr(base)
    except (ValueError, OverflowError):
        return []
    result = []
    for label, (encoding, first_row), prefixes in JIS_EDITIONS:
        source = char
        if label == 'JIS78':
            source = JIS78_CODE_OF.get(char, char)
        if source is None or (label in ('JIS78', 'JIS83') and char in JIS83_ABSENT):
            continue
        code = jis_code(source, encoding, first_row)
        if code:
            result.append((label, ['%s-%s' % (prefix, code) for prefix in prefixes]))
    return result


def reference_for_glyph(font, glyph):
    """Resolve a suffixed glyph to its unsuffixed reference character."""
    if glyph is None:
        return None, None
    base_name = glyph.name.split('.', 1)[0]
    suffixed = base_name != glyph.name
    source = glyph
    if suffixed:
        try:
            source = font.glyphs[base_name]
        except KeyError:
            source = None
    # Prefer the base character even when the alternate has a private-use code.
    unicode_hex = getattr(source, 'unicode', None)
    if unicode_hex:
        try:
            return int(unicode_hex, 16), base_name
        except ValueError:
            pass
    match = re.fullmatch(r'(?:uni|u)([0-9a-f]{4,6})', base_name, re.IGNORECASE)
    if match:
        code = int(match.group(1), 16)
        if code <= 0x10FFFF:
            return code, base_name
    if len(base_name) == 1 and unicodedata.name(base_name, '').startswith(
            ('CJK UNIFIED IDEOGRAPH-', 'CJK COMPATIBILITY IDEOGRAPH-')):
        return ord(base_name), base_name
    if suffixed and base_name:
        info = Glyphs.glyphInfoForName(base_name)
        unicode_hex = getattr(info, 'unicode', None) or getattr(glyph, 'unicode', None)
        if unicode_hex:
            try:
                return int(unicode_hex, 16), base_name
            except ValueError:
                pass
    return None, base_name


def append_variant_to_tab(tab, font, base_name, suffix):
    target = '%s.%s' % (base_name.split('.', 1)[0], suffix)
    try:
        glyph = font.glyphs[target]
    except KeyError:
        glyph = None
    if glyph is None:
        glyph = GSGlyph(target)
        font.glyphs.append(glyph)
    layers = list(tab.layers)
    index = min(max(int(tab.layersCursor), 0), len(layers))
    active = tab.activeLayer()
    master_id = getattr(active, 'associatedMasterId', None)
    try:
        layer = glyph.layers[master_id] if master_id else glyph.layers[0]
    except (KeyError, IndexError):
        layer = glyph.layers[0]
    layers.insert(index, layer)
    tab.layers = layers
    tab.layersCursor = index
    tab.redraw()


class HanVariantReference(PalettePlugin):
    @objc.python_method
    def settings(self):
        self.name = tr('name')
        self.ivd = load_ivd()
        self.current_base = None
        self.current_tab = None
        self.base_name = None
        self.images = {}
        self.missing = set()
        self.loading = set()
        self.current_names = set()
        self.last_width = 0
        self.last_height = 0
        self.last_variant_click = None
        self.size = restored_grid_size(Glyphs.defaults.get(SIZE_DEFAULTS_KEY))
        self.min = 180
        self.max = 900
        # Glyphs uses GSPaletteView to attach the palette controller and resize handle.
        self.dialog = objc.lookUpClass('GSPaletteView').alloc().initWithFrame_(NSMakeRect(0, 0, 250, 350))
        self.dialog.setTranslatesAutoresizingMaskIntoConstraints_(False)
        # Keep the native resize handle at the bottom clear of interactive controls.
        self.scroll = NSScrollView.alloc().initWithFrame_(NSMakeRect(0, 40, 250, 310))
        self.scroll.setHasVerticalScroller_(True)
        self.scroll.setDrawsBackground_(False)
        self.scroll.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
        self.scroll.setPostsFrameChangedNotifications_(True)
        NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
            self, 'scrollFrameChanged:', NSViewFrameDidChangeNotification, self.scroll)
        self.content = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, 250, 320))
        self.scroll.setDocumentView_(self.content)
        self.dialog.addSubview_(self.scroll)
        self.slider = NSSlider.alloc().initWithFrame_(NSMakeRect(14, 8, 222, 28))
        self.slider.setMinValue_(MIN_GRID_SIZE)
        self.slider.setMaxValue_(MAX_GRID_SIZE)
        self.slider.setDoubleValue_(self.size)
        self.slider.setContinuous_(True)
        self.slider.setAutoresizingMask_(NSViewWidthSizable | NSViewMaxYMargin)
        self.slider.setTarget_(self)
        self.slider.setAction_('sizeChanged:')
        self.slider.setAccessibilityLabel_(tr('slider'))
        self.dialog.addSubview_(self.slider)
        self.render()

    @objc.python_method
    def start(self):
        Glyphs.addCallback(self.update, UPDATEINTERFACE)

    @objc.python_method
    def __del__(self):
        try:
            Glyphs.removeCallback(self.update)
            NSNotificationCenter.defaultCenter().removeObserver_(self)
        except Exception:
            pass

    @objc.python_method
    def update(self, sender):
        try:
            tab = sender.object()
            if not isinstance(tab, GSEditViewController):
                tab = getattr(Glyphs.font, 'currentTab', None)
            layer = tab.activeLayer() if tab is not None else None
            glyph = layer.parent if layer is not None else None
            base, base_name = reference_for_glyph(tab.parent, glyph) if tab is not None else (None, None)
            width = self.available_width()
            if base != self.current_base or base_name != self.base_name or tab is not self.current_tab:
                self.current_base = base
                self.current_tab = tab
                self.base_name = base_name
                self.request_images()
                self.render()
            elif abs(width - self.last_width) > 2:
                self.render()
        except Exception as error:
            print('Han Variant Reference update:', error)

    @objc.python_method
    def available_width(self):
        return max(120, int(self.scroll.contentView().bounds().size.width))

    @objc.python_method
    def request_images(self):
        base = self.current_base
        if base is None:
            self.current_names = set()
            return
        names = [glyphwiki_name(base, region=region) for _, region in REGIONS]
        names += [glyphwiki_name(base, selector=selector) for selector, _, _ in self.ivd.get(base, [])]
        for _, candidates in jis_candidates(base):
            names += candidates
        self.current_names = set(names)
        for name in self.current_names:
            if name not in self.images and name not in self.missing and name not in self.loading:
                self.loading.add(name)
                threading.Thread(target=self.fetch_image, args=(name,), daemon=True).start()

    @objc.python_method
    def label(self, title, x, y, width, size=11, bold=False, center=False):
        field = NSTextField.alloc().initWithFrame_(NSMakeRect(x, y, width, 18))
        field.setStringValue_(title)
        field.setBezeled_(False)
        field.setDrawsBackground_(False)
        field.setEditable_(False)
        field.setSelectable_(False)
        if center:
            field.setAlignment_(NSTextAlignmentCenter)
        field.setFont_(NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size))
        self.content.addSubview_(field)

    @objc.python_method
    def visible_items(self):
        base = self.current_base
        if base is None:
            return [], [], []
        regions = [(label, glyphwiki_name(base, region=region), None)
                   for label, region in REGIONS
                   if glyphwiki_name(base, region=region) in self.images]
        seen = set()
        variants = []
        for selector, collection, identifier in self.ivd.get(base, []):
            name = glyphwiki_name(base, selector=selector)
            if selector not in seen and name in self.images:
                number = selector - 0xE0100 + 17
                variants.append(('VS%d' % number, name, 'uv%03d' % number))
                seen.add(selector)
        jis = []
        for label, candidates in jis_candidates(base):
            for name in candidates:
                if name in self.images:
                    jis.append((label, name, JIS_SUFFIXES[label]))
                    break
                if name not in self.missing:
                    # Wait for the preferred glyph rather than flashing the fallback.
                    break
        return regions, jis, variants

    @objc.python_method
    def tile(self, title, image_name, suffix, x, y, size):
        button = NSButton.alloc().initWithFrame_(NSMakeRect(x, y, size, size + 18))
        button.setBordered_(False)
        button.setTitle_(title)
        button.setFont_(NSFont.systemFontOfSize_(11))
        button.setImagePosition_(NSImageAbove)
        button.cell().setImageScaling_(NSImageScaleProportionallyUpOrDown)
        button.setImage_(self.images[image_name])
        if suffix is not None:
            button.setIdentifier_(suffix)
            button.setTarget_(self)
            button.setAction_('tileClicked:')
            button.setToolTip_(tr('insert') % title)
        self.content.addSubview_(button)

    @objc.python_method
    def render(self):
        for subview in list(self.content.subviews()):
            subview.removeFromSuperview()
        width = self.available_width()
        self.last_width = width
        size = int(self.size)
        for image in self.images.values():
            image.setSize_((size, size))
        gap = 4 if size < 64 else 6
        cols = max(1, int((width - 16 + gap) // (size + gap)))
        regions, jis, variants = self.visible_items()
        sections = []
        if regions:
            sections.append((tr('regional'), regions))
        if jis:
            sections.append(('JIS', jis))
        if variants:
            sections.append(('IVD', variants))
        tile_height = size + 18
        height = 8
        for _, items in sections:
            rows = (len(items) + cols - 1) // cols
            height += 20 + rows * (tile_height + gap) + 4
        viewport_height = max(100, int(self.scroll.contentView().bounds().size.height))
        self.last_height = viewport_height
        height = max(height, viewport_height)
        self.content.setFrame_(NSMakeRect(0, 0, width, height))
        y = height - 8
        for heading, items in sections:
            y -= 18
            self.label(heading, 8, y, width - 16, bold=True)
            y -= 4
            for index, (title, name, suffix) in enumerate(items):
                row, col = divmod(index, cols)
                x = 8 + col * (size + gap)
                tile_y = y - (row + 1) * (tile_height + gap) + gap
                self.tile(title, name, suffix, x, tile_y, size)
            y -= ((len(items) + cols - 1) // cols) * (tile_height + gap) + 4
        self.scroll.contentView().scrollToPoint_((0, max(0, height - viewport_height)))
        self.scroll.reflectScrolledClipView_(self.scroll.contentView())

    def scrollFrameChanged_(self, notification):
        viewport_height = max(100, int(self.scroll.contentView().bounds().size.height))
        if (abs(self.available_width() - self.last_width) > 2 or
                abs(viewport_height - self.last_height) > 2):
            self.render()

    def sizeChanged_(self, sender):
        self.size = restored_grid_size(sender.doubleValue())
        Glyphs.defaults[SIZE_DEFAULTS_KEY] = self.size
        self.render()

    @objc.python_method
    def fetch_image(self, name):
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            path = os.path.join(CACHE_DIR, name + '.svg')
            if not os.path.exists(path):
                url = 'https://glyphwiki.org/glyph/%s.svg' % name
                result = subprocess.run(['/usr/bin/curl', '-fLsS', '--max-time', '12', url], capture_output=True, timeout=15)
                if result.returncode or b'<svg' not in result.stdout[:512]:
                    callAfter(self.image_missing, name)
                    return
                with open(path, 'wb') as output:
                    output.write(result.stdout)
            callAfter(self.image_ready, name, path)
        except Exception as error:
            print('Han Variant Reference image %s: %s' % (name, error))
            callAfter(self.image_missing, name)

    @objc.python_method
    def image_ready(self, name, path):
        self.loading.discard(name)
        image = NSImage.alloc().initWithContentsOfFile_(path)
        if image:
            image.setSize_((self.size, self.size))
            self.images[name] = image
            if name in self.current_names:
                self.render()
        else:
            self.image_missing(name)

    @objc.python_method
    def image_missing(self, name):
        self.loading.discard(name)
        self.missing.add(name)
        if name in self.current_names and name.startswith('j'):
            # A missing preferred JIS glyph can unblock its fallback.
            self.render()

    def tileClicked_(self, sender):
        suffix = sender.identifier()
        now = time.monotonic()
        previous = self.last_variant_click
        event = NSApp.currentEvent()
        is_double_click = bool(event and event.clickCount() >= 2)
        if previous and previous[0] == suffix and now - previous[1] <= 0.5:
            is_double_click = True
        if not is_double_click:
            self.last_variant_click = (suffix, now)
            return
        self.last_variant_click = None
        try:
            if self.current_tab is not None:
                append_variant_to_tab(self.current_tab, self.current_tab.parent, self.base_name, suffix)
        except Exception as error:
            Glyphs.showNotification(tr('name'), str(error))

    @objc.python_method
    def __file__(self):
        return __file__
