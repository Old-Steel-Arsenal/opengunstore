// Draft reply in a mail composer (TipTap): what the employee typed above the quoted mail goes into the box they say
// their points in, and the draft takes its place. Used by the store's own CRM pages (crm_ui/src/components/
// EmailComposer.vue) and put in front of the Frappe CRM page script (crm/setup.py, which drops the "export"s).

export const isMedia = (node) => /image|video|table|iframe/i.test(node.type.name)
const draftSquash = (text) => (text || '').replace(/\s+/g, '')

/** A node's words as plain text: a line per block, a link with its address, nothing of a picture or a table. */
export function draftText(node) {
  if (isMedia(node)) return ''
  if (node.isText) {
    const href = node.marks.find((m) => m.type.name === 'link')?.attrs.href
    return href && !href.endsWith(node.text) ? `${node.text} (${href})` : node.text
  }
  if (node.type.name === 'hardBreak') return '\n'
  if (node.isLeaf) return node.type.spec.leafText?.(node) || node.attrs.label || ''
  const parts = []
  node.forEach((child) => parts.push(draftText(child)))
  return parts.join(node.inlineContent ? '' : '\n')
}

/** The top-level nodes before *end*, each { node, signed }: signed where they are *signature* (its text). */
export function draftBlocks(doc, end, signature) {
  const blocks = []
  doc.forEach((node, pos) => { if (pos < end) blocks.push({ node, signed: false }) })
  const want = draftSquash(signature)
  for (let i = blocks.length - 1; want && i >= 0; i--) {
    let text = ''
    for (let j = i; j < blocks.length && text.length < want.length; j++) {
      text += draftSquash(blocks[j].node.textContent)
      if (text !== want) continue
      for (let k = i; k <= j; k++) blocks[k].signed = true
      return blocks
    }
  }
  return blocks
}

/** What is typed in *blocks*, without the signature. */
export const draftTyped = (blocks) => blocks.filter((b) => !b.signed).map((b) => draftText(b.node)).join('\n').replace(/\n{3,}/g, '\n\n').trim()

/** What the box opens with: what is typed, but the points of the *last* draft ({ text, points }) while that draft is
 *  still what stands there, edited or not. A draft written from no points is an outline to fill in: once it is
 *  filled in, it is what the employee says. */
export function draftPoints(typed, last) {
  if (!last?.text || !typed) return typed
  if (!last.points) return typed === last.text ? '' : typed
  const lines = new Set(last.text.split('\n').filter((line) => line.trim()))
  return typed.split('\n').some((line) => lines.has(line)) ? last.points : typed
}

/** What plain text cannot carry, or is not the employee's to lose: the signature, pictures, tables, videos. */
function draftKept(blocks) {
  const kept = []
  const media = (node) => {
    if (isMedia(node)) kept.push(node.isInline ? { type: 'paragraph', content: [node.toJSON()] } : node.toJSON())
    else node.forEach(media)
  }
  for (const { node, signed } of blocks) signed ? kept.push(node.toJSON()) : media(node)
  return kept
}

/** A chain that puts *html* in place of *blocks* (everything before *end*), the kept ones after it. Something typed
 *  that was not in the box (*seen*) stays too. */
export function draftPlace(editor, end, blocks, html, seen) {
  const kept = draftTyped(blocks) === seen ? draftKept(blocks) : blocks.map((b) => b.node.toJSON())
  const chain = editor.chain()
  return kept.length ? chain.insertContentAt({ from: 0, to: end }, kept).insertContentAt(0, html) : chain.insertContentAt({ from: 0, to: end }, html)
}
