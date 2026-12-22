// What to show of a customer's mail: other people wrote it, so it is cleaned here and drawn in a frame without scripts.
import DOMPurify from 'dompurify'
import { escapeHtml } from './format.js'

const OUTLOOK_QUOTE = '#appendonsend, #divRplyFwdMsg, #mail-editor-reference-message-container'
const QUOTE = '.gmail_quote, .yahoo_quoted, blockquote'
const blank = (node) => !node.textContent.trim() && !node.querySelector?.('img, table')

/** The nodes after *el* in its parents, up to the mail's root. */
function after(el, root) {
  const out = []
  for (let node = el; node !== root; node = node.parentNode) {
    for (let next = node.nextSibling; next; next = next.nextSibling) out.push(next)
  }
  return out
}
/** Marks the mail this one answers, when that ends it, so it can be folded. */
function markQuote(root) {
  const outlook = root.querySelector(OUTLOOK_QUOTE)
  const quote = outlook || [...root.querySelectorAll(QUOTE)].find((el) => after(el, root).every(blank))
  if (!quote) return false
  const parts = outlook ? [quote, ...after(quote, root)] : [quote]
  for (const node of parts) {
    if (node.nodeType === Node.TEXT_NODE) {
      if (!node.textContent.trim()) continue
      const span = node.ownerDocument.createElement('span')
      node.replaceWith(span)
      span.append(node)
      span.dataset.quoted = ''
    } else if (node.dataset) node.dataset.quoted = ''
  }
  const rest = root.cloneNode(true)
  rest.querySelectorAll('[data-quoted]').forEach((n) => n.remove())
  if (!blank(rest)) return true
  root.querySelectorAll('[data-quoted]').forEach((n) => delete n.dataset.quoted)   // nothing but the quote: show it
  return false
}

export function readable(html) {
  const root = DOMPurify.sanitize(html, { RETURN_DOM: true, FORBID_TAGS: ['form', 'input', 'button', 'textarea', 'select', 'base', 'meta', 'link'], ALLOW_DATA_ATTR: false })
  const quoted = markQuote(root)
  // Mail with colors of its own is written for white paper.
  const paper = /\b(bgcolor|background(-color)?\s*:|color\s*:)/i.test(root.innerHTML)
  return { html: root.innerHTML, quoted, paper }
}

export function frameDocument({ html, paper }, dark) {
  const plain = dark && !paper
  return `<!doctype html><html><head><meta charset="utf-8"><base target="_blank">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src * data:; style-src 'unsafe-inline'; font-src *">
<style>html{color-scheme:${plain ? 'dark' : 'light'};background:${plain ? 'transparent' : dark ? '#fff' : 'transparent'}}
body{display:flow-root;margin:0;padding:${dark && paper ? '12px' : '0'};font:15px/1.55 Inter,system-ui,-apple-system,"Segoe UI",sans-serif;color:${plain ? '#d4d4d4' : '#383838'};overflow-wrap:anywhere}
img,video{max-width:100%;height:auto}table{max-width:100%}p{margin:0 0 .75em}pre{white-space:pre-wrap}
blockquote{margin:.75em 0 0;padding-left:.9em;border-left:2px solid #c7c7c7}a{color:${plain ? '#8ab4f8' : '#0b57d0'}}
html:not(.open) [data-quoted]{display:none!important}</style></head><body>${html}</body></html>`
}

const editable = (html) => DOMPurify.sanitize(html, { FORBID_TAGS: ['style', 'form', 'input', 'button', 'textarea', 'select'] })
export const clean = editable

/** The answered mail as the composer quotes it. */
export function quoteOf(mail) {
  const when = new Date(mail.at).toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short' })
  return `<blockquote><p>On ${when}, ${escapeHtml(mail.sender_name)} wrote:</p>${editable(mail.html)}</blockquote>`
}
/** The answered mail's text, by which the server knows it. */
export const quotedText = (mail) => new DOMParser().parseFromString(editable(mail.html), 'text/html').body.innerText.replace(/\s+/g, ' ').trim().slice(0, 1000)
