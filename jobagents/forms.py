"""Form agent's hands: reads, fills and, only after approval, submits an application form.

Anything meant to stop automation (a CAPTCHA, a login, a site that bans bots) is handed to the
user. It is never worked around.
"""
from __future__ import annotations

import re
from collections import Counter
from urllib.parse import urljoin, urlparse

from .models import Field, FieldAnswer

# These sites forbid automated applications or tie them to a personal login.
HANDS_OFF = ("linkedin.com", "indeed.com", "naukri.com", "glassdoor.com", "glassdoor.co.in", "monster.com",
             "foundit.in", "internshala.com", "wellfound.com", "instahyre.com", "ziprecruiter.com", "dice.com")


class NeedsUser(Exception):
    """Stop and hand this application to the user."""


class FormChanged(Exception):
    """The form is not the one the user approved."""


class Uncertain(Exception):
    """Submit was pressed but nothing confirmed it."""


READ_FORM = r"""() => {
  const text = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
  const byIds = ids => (ids || '').split(/\s+/).map(i => text(document.getElementById(i))).join(' ').trim();
  const shown = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const own = e => byIds(e.getAttribute('aria-labelledby')) || (e.labels && e.labels[0] ? text(e.labels[0]) : '')
    || e.getAttribute('aria-label') || '';
  const near = e => { for (let p = e.parentElement, i = 0; p && i < 4 && p.tagName !== 'FORM'; p = p.parentElement, i++) {
    const l = p.querySelector('label, legend, .label, .application-label'); if (l && text(l)) return text(l); } return ''; };
  const group = e => { const g = e.closest('fieldset, [role=radiogroup], [role=group]');
    return g ? (text(g.querySelector('legend')) || byIds(g.getAttribute('aria-labelledby')) || g.getAttribute('aria-label') || '') : ''; };
  const out = [], radios = {}; let n = 0;
  for (const e of document.querySelectorAll('[data-ja]')) e.removeAttribute('data-ja');
  for (const e of document.querySelectorAll('input, textarea, select')) {
    const t = (e.type || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'search'].includes(t) || e.disabled) continue;
    if (/captcha/i.test(e.name + e.id)) continue;
    const choice = t === 'radio' || t === 'checkbox';
    if (t !== 'file' && !shown(e) && !(choice && e.labels && e.labels[0] && shown(e.labels[0]))) continue;
    if (t !== 'file' && e.closest('[aria-hidden=true]')) continue;
    const id = 'ja' + (n++); e.setAttribute('data-ja', id);
    let label = own(e) || near(e) || e.placeholder || e.name || '';
    let required = e.required || e.getAttribute('aria-required') === 'true';
    if (t === 'radio') {
      const k = e.name || id, opt = own(e) || e.value;
      if (radios[k]) { radios[k].options.push(opt); radios[k].ids.push(id); radios[k].required ||= required;
        if (e.checked) radios[k].default = opt; continue; }
      const g = group(e) || near(e) || e.name;
      radios[k] = {id, ids: [id], name: e.name, label: g, kind: 'radio', required, options: [opt],
                   default: e.checked ? opt : ''};
      out.push(radios[k]); continue;
    }
    let kind = 'text', options = [], def = '';
    if (e.tagName === 'TEXTAREA') { kind = 'textarea'; def = e.value; }
    else if (e.tagName === 'SELECT') { kind = 'select';
      options = [...e.options].filter(o => o.value !== '' && !o.disabled).map(o => text(o));
      const o = e.options[e.selectedIndex]; def = o && o.value !== '' && !o.disabled ? text(o) : ''; }
    else if (choice) { kind = 'checkbox'; def = e.checked ? 'yes' : '';
      const g = group(e); if (g && g !== label) label = g + ': ' + label; }
    else if (t === 'file' || t === 'password') kind = t;
    else { if (e.getAttribute('role') === 'combobox') kind = 'combobox'; def = e.value; }
    out.push({id, ids: [id], name: e.name || e.id || '', label, kind, required, options, default: def});
  }
  return out.map(f => ({...f, required: f.required || /[*✱]\s*$/.test(f.label)}));
}"""

# The first box the browser itself would refuse, so submit isn't pressed for nothing.
INVALID = r"""() => {
  const f = document.querySelector('[data-ja]')?.closest('form');
  if (!f || f.noValidate) return '';
  const e = [...f.elements].find(e => e.willValidate && !e.validity.valid);
  return e ? ((e.labels && e.labels[0] && e.labels[0].textContent) || e.name || 'a required box').trim() : '';
}"""

SHOWS = r"""(e, value) => {
  const flat = s => (s || '').replace(/\s+/g, ' ').trim();
  for (let p = e, i = 0; p && i < 5; p = p.parentElement, i++)
    if (flat(p.value).includes(flat(value)) || flat(p.innerText).includes(flat(value))) return true;
  return false;
}"""

IN_FORM = "e => !!(e.form || e.closest('form'))?.querySelector('[data-ja]')"

SUBMIT = re.compile(r"^\s*(submit|send|apply|submit (my |your )?application|send application|apply now)\s*$", re.I)
NEXT = re.compile(r"^\s*(next|continue|save (and|&) continue)\s*$", re.I)
THANKS = re.compile(r"thank(s| you) for (applying|your (application|interest|submission))|"
                    r"application (has been |was |is )?(successfully )?(submitted|received|sent)|"
                    r"(we|we've|we have) received your application|successfully (submitted|applied)", re.I)
DONE_URL = re.compile(r"thank|confirm|success|submitted", re.I)


def is_hands_off(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in HANDS_OFF)


def _clean(label: str) -> str:
    return re.sub(r"\s*[*✱]\s*$", "", label).strip()


def _same(a: str, b: str) -> bool:
    return a.split() == b.split()


class Form:
    """One open application page."""

    def __init__(self, page):
        self.page = page
        self.frame = page
        self.raw: dict[str, dict] = {}
        self.fields: list[Field] = []
        self.pressed = False  # True from the moment submit may have been clicked

    # ------------------------------------------------------------ reading
    def open(self, url: str) -> "Form":
        if urlparse(url).scheme not in ("http", "https"):
            raise NeedsUser("The apply link isn't a normal web address.")
        if is_hands_off(url):
            raise NeedsUser("This site doesn't allow automated applications. Your documents are ready to upload.")
        self._go(url)
        if not self._read():
            link = self.page.get_by_role("link", name=re.compile(r"^\s*apply\b", re.I)).or_(
                self.page.get_by_role("button", name=re.compile(r"^\s*apply\b", re.I)))
            if link.count():
                href = link.first.get_attribute("href")
                if href and link.first.get_attribute("target") == "_blank":
                    self._go(urljoin(self.page.url, href))  # it would open a tab we aren't looking at
                else:
                    link.first.click()
                    self._arrived()
                self._read()
        if not self.fields:
            raise NeedsUser("I couldn't find an application form on this page.")
        if any(f.kind == "password" for f in self.fields):
            raise NeedsUser("This employer needs an account. Sign in and apply there with the prepared documents.")
        if not self._button(SUBMIT):
            multi = self._button(NEXT)
            raise NeedsUser("This form has several pages, which I can't fill yet." if multi
                            else "I couldn't find the submit button on this form.")
        return self

    def _go(self, url: str) -> None:
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception:
            raise NeedsUser("The employer's page didn't open. The job may be gone, or try again later.") from None
        self._arrived()

    def _arrived(self) -> None:
        self._settle()
        if is_hands_off(self.page.url):
            raise NeedsUser("The link leads to a site that doesn't allow automated applications.")
        self._blocked()

    def _settle(self) -> None:
        try:
            self.page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass  # busy pages never go idle, the form is usually there already

    def _blocked(self) -> None:
        for fr in self.page.frames:
            if re.search(r"captcha|challenges\.cloudflare", fr.url) and "size=invisible" not in fr.url:
                try:
                    box = fr.frame_element().bounding_box()
                except Exception:
                    continue
                if box and box["width"] > 60 and box["height"] > 40:
                    raise NeedsUser("This page asks for a human check (CAPTCHA). Please finish this one yourself.")

    def _read(self) -> bool:
        best: tuple[int, object, list] = (0, self.page, [])
        for fr in self.page.frames:
            try:
                raw = fr.evaluate(READ_FORM)
            except Exception:
                continue
            if len(raw) > best[0]:
                best = (len(raw), fr, raw)
        # One or two boxes is a search bar or newsletter signup, not an application.
        if best[0] < 3 and not any(r["kind"] == "file" for r in best[2]):
            self.fields = []
            return False
        self.frame, self.raw, self.fields = best[1], {}, []
        for r in best[2]:
            label = _clean(r["label"])[:400]
            key = base = f"{r['kind']}|{r['name']}|{label}"
            i = 2
            while key in self.raw:
                key, i = f"{base}|{i}", i + 1
            if r["kind"] == "combobox":
                r["options"] = self._combo_options(r["id"])
            self.raw[key] = r
            self.fields.append(Field(key=key, label=label, kind=r["kind"], required=r["required"],
                                     options=r["options"][:300], default=r["default"]))
        return True

    def _el(self, ja: str):
        return self.frame.locator(f'[data-ja="{ja}"]')

    def _combo_options(self, ja: str) -> list[str]:
        el = self._el(ja)
        try:
            el.click(timeout=3000)
            self.page.wait_for_timeout(250)
            return [t.strip() for t in self.frame.get_by_role("option").all_inner_texts() if t.strip()]
        except Exception:
            return []
        finally:
            self.page.keyboard.press("Escape")

    def _button(self, name: re.Pattern):
        """The button inside the form wins: many pages also have an 'Apply' that only scrolls down."""
        found = []
        for b in self.frame.locator("button, input[type=submit], [role=button]").all():
            text = b.get_attribute("value") or b.inner_text() or ""
            if b.is_visible() and name.match(text):
                found.append((not b.evaluate(IN_FORM), not re.match(r"\s*(submit|send)", text, re.I), len(found), b))
        return min(found, key=lambda x: x[:3])[3] if found else None

    # ------------------------------------------------------------ filling
    def fill(self, answers: list[FieldAnswer], files: dict[str, str]) -> None:
        if any(a.key not in self.raw for a in answers):
            raise FormChanged("The employer changed this form since you approved it.")
        # Files first: some sites read the resume and overwrite other boxes with what they find in it.
        for a in answers:
            r = self.raw[a.key]
            if r["kind"] == "file" and a.value:
                if a.value not in files:
                    raise NeedsUser(f"There's no file ready for '{self._name(a)}'.")
                self._el(r["id"]).set_input_files(files[a.value])
                self.page.wait_for_timeout(1500)
        for a in answers:
            r = self.raw[a.key]
            el, kind = self._el(r["id"]), r["kind"]
            if kind == "checkbox":
                self._tick(r["id"], a.value == "yes")  # also unticks a box the site ticked for you
            elif kind in ("text", "textarea"):
                want = a.value or r["default"]
                if el.input_value() != want:
                    el.fill(want)
            elif not a.value or kind == "file":
                continue
            elif kind == "select":
                option = next((o for o in self._option_texts(el) if _same(o, a.value)), None)
                if option is None:
                    raise NeedsUser(f"'{a.value}' isn't a choice for '{self._name(a)}'.")
                el.select_option(label=option)
            elif kind == "radio":
                self._tick(self._radio(a), True)
            elif kind == "combobox":
                self._pick(el, a)
        self._verify(answers)
        self._nothing_new()

    def _name(self, a: FieldAnswer) -> str:
        return a.key.split("|")[2][:80] or "one of the boxes"

    @staticmethod
    def _option_texts(el) -> list[str]:
        return el.evaluate("e => [...e.options].map(o => o.label || o.text)")

    def _radio(self, a: FieldAnswer) -> str:
        r = self.raw[a.key]
        i = next((i for i, o in enumerate(r["options"]) if _same(o, a.value)), None)
        if i is None:
            raise NeedsUser(f"'{a.value}' isn't a choice for '{self._name(a)}'.")
        return r["ids"][i]

    def _tick(self, ja: str, on: bool) -> None:
        el = self._el(ja)
        if el.is_checked() == on:
            return
        if el.is_visible():
            el.set_checked(on)
        else:  # styled inputs are hidden, their label takes the click
            el.evaluate("e => e.labels[0].click()")

    def _pick(self, el, a: FieldAnswer) -> None:
        el.click()
        el.press_sequentially(a.value[:60], delay=15)
        opt = self.frame.get_by_role("option", name=a.value, exact=True)
        try:
            opt.first.click(timeout=5000)
        except Exception:
            raise NeedsUser(f"I couldn't choose '{a.value}' for '{self._name(a)}'.") from None

    def _verify(self, answers: list[FieldAnswer]) -> None:
        """What is on the page must be exactly what was approved."""
        strip = lambda s: re.sub(r"[\s()\-]+", "", s)
        for a in answers:
            r = self.raw[a.key]
            el, kind = self._el(r["id"]), r["kind"]
            ok = True
            if kind in ("text", "textarea"):
                ok = strip(el.input_value()) == strip(a.value or r["default"])
            elif kind == "select":
                now = el.evaluate("e => { const o = e.options[e.selectedIndex]; return o && o.value !== '' ? o.text : '' }")
                ok = _same(now, a.value or r["default"])
            elif kind == "checkbox":
                ok = el.is_checked() == (a.value == "yes")
            elif kind == "radio" and a.value:
                ok = self._el(self._radio(a)).is_checked()
            elif kind == "combobox" and a.value:
                ok = el.evaluate(SHOWS, a.value)
            if not ok:
                raise NeedsUser(f"The form didn't accept the answer for '{self._name(a)}'.")

    def _nothing_new(self) -> None:
        """Some answers open extra questions. A required one the user never saw stops the send."""
        sig = lambda r: (r["kind"], r["name"] or _clean(r["label"]))
        known = {sig(r) for r in self.raw.values()}
        for r in self.frame.evaluate(READ_FORM):
            if r["required"] and sig(r) not in known:
                raise NeedsUser(f"The form asked something new after it was filled: '{_clean(r['label'])[:120]}'.")

    # ------------------------------------------------------------ submitting
    def check_same(self, approved: list[Field]) -> None:
        sig = lambda fs: {(f.key, f.required, tuple(f.options), f.default) for f in fs}
        if sig(approved) != sig(self.fields):
            raise FormChanged("The employer changed this form since you approved it.")

    def _thanks(self) -> Counter:
        """Every confirmation-like phrase showing right now, and how often."""
        found: Counter = Counter()
        for fr in self.page.frames:
            try:
                text = fr.locator("body").inner_text(timeout=1000)
            except Exception:
                continue
            found.update(" ".join(m.group(0).lower().split()) for m in THANKS.finditer(text))
        return found

    def _gone(self) -> bool:
        """True once the form we filled is no longer on the page."""
        try:
            return not any(e.is_visible() for e in self.frame.locator("[data-ja]").all())
        except Exception:
            return False  # mid-navigation, look again in a second

    def submit(self) -> str:
        """Presses submit exactly once. Returns the confirmation text."""
        self._blocked()
        button = self._button(SUBMIT)
        if button is None:
            raise NeedsUser("The submit button disappeared.")
        if bad := self.frame.evaluate(INVALID):
            raise NeedsUser(f"The form won't accept '{_clean(bad)[:80]}' as it is.")
        # Plenty of job pages say "thank you for your interest" before you apply, so only
        # words that show up after the click count.
        before, path = self._thanks(), urlparse(self.page.url).path
        self.pressed = True
        try:
            button.click(timeout=15000)
        except Exception:
            pass  # it may have gone through anyway, so never press again: wait and see
        for _ in range(20):
            self.page.wait_for_timeout(1000)
            new, gone = self._thanks() - before, self._gone()
            for phrase in new:
                if gone or "interest" not in phrase:
                    return phrase
            after = urlparse(self.page.url).path
            if gone and after != path and DONE_URL.search(after) and not DONE_URL.search(path):
                return "the site moved to its confirmation page"
            try:
                self._blocked()
            except NeedsUser:
                raise Uncertain("A human check came up after I pressed submit, so it probably wasn't sent. "
                                "Check the site before trying again.") from None
        raise Uncertain("I pressed submit but saw no confirmation. Check your email or the site before trying again.")

    def screenshot(self, path: str) -> None:
        self.page.screenshot(path=path, full_page=True)
