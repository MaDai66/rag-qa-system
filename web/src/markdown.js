// 模型返回的是 Markdown，直接当纯文本渲染会把 ** 和编号原样露出来。
// 支持标题、列表、代码、分隔线和模型常用的 Markdown 表格。
// 产出的是结构化数据，模板用 v-for 渲染，不碰 v-html，所以不存在注入问题。

const INLINE_RE = /(\\[\\`*_|]|\*\*[^*\n]+\*\*|`[^`]+`)/g

function decodeEntities(text) {
  const named = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: '\u00a0' }
  return text.replace(/&(#x[\da-f]+|#\d+|amp|lt|gt|quot|apos|nbsp);/gi, (raw, entity) => {
    if (!entity.startsWith('#')) return named[entity.toLowerCase()]
    const hex = entity[1].toLowerCase() === 'x'
    const point = Number.parseInt(entity.slice(hex ? 2 : 1), hex ? 16 : 10)
    return point > 0 && point <= 0x10ffff && !(point >= 0xd800 && point <= 0xdfff)
      ? String.fromCodePoint(point) : raw
  })
}

export function parseInline(text) {
  const parts = []
  let last = 0
  for (const m of String(text).matchAll(INLINE_RE)) {
    if (m.index > last) parts.push({ t: 'text', v: decodeEntities(text.slice(last, m.index)) })
    const raw = m[0]
    if (raw.startsWith('\\')) parts.push({ t: 'text', v: raw[1] })
    else if (raw.startsWith('**')) parts.push({ t: 'strong', v: decodeEntities(raw.slice(2, -2)) })
    else parts.push({ t: 'code', v: raw.slice(1, -1) })
    last = m.index + raw.length
  }
  if (last < text.length) parts.push({ t: 'text', v: decodeEntities(text.slice(last)) })
  return parts
}

const RE_H = /^(#{1,6})\s+(.*)$/
const RE_OL = /^\s*(\d+)[.、)]\s+(.*)$/
const RE_UL = /^\s*[-*+]\s+(.*)$/
const RE_FENCE = /^\s*```/
const RE_HR = /^\s*(-{3,}|\*{3,})\s*$/
const RE_CELL_DIVIDER = /^:?-{3,}:?$/

function tableCells(line) {
  const row = line.trim().replace(/^\\\|/, '|')
  const cells = row.split(/(?<!\\)\|/)
  if (cells[0] === '') cells.shift()
  if (cells.at(-1) === '') cells.pop()
  return cells.map(cell => cell.trim())
}

function tableHeader(line, divider) {
  if (!line?.includes('|') || !divider?.includes('|')) return null
  const cells = tableCells(line)
  const separators = tableCells(divider)
  return cells.length > 1 && separators.length === cells.length &&
    separators.every(cell => RE_CELL_DIVIDER.test(cell)) ? cells : null
}

function compactTable(line) {
  if (!/^\s*\\?\|/.test(line)) return null
  const divider = line.match(/\|\s*(?=\|\s*:?-{3,}\s*:?\s*\|)/)
  if (!divider) return null
  const head = line.slice(0, divider.index + 1)
  const tail = line.slice(divider.index + divider[0].length)
  const rows = tail.split(/(?<!\\)\|\s+(?=\|)/).map((row, i, all) =>
    i < all.length - 1 ? row + '|' : row)
  const header = tableHeader(head, rows[0])
  return header && rows.length > 1 && rows.slice(1).every(row => tableCells(row).length === header.length)
    ? [head, ...rows] : null
}

function skipBlank(lines, i) {
  while (i < lines.length && !lines[i].trim()) i++
  return i
}

export function parseBlocks(src) {
  const lines = String(src || '').replace(/\r\n/g, '\n').split('\n')
  const blocks = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i]

    if (!line.trim()) {
      i++
      continue
    }

    if (RE_FENCE.test(line)) {
      const buf = []
      i++
      while (i < lines.length && !RE_FENCE.test(lines[i])) buf.push(lines[i++])
      i++
      blocks.push({ type: 'code', text: buf.join('\n') })
      continue
    }

    const h = line.match(RE_H)
    if (h) {
      blocks.push({ type: 'h', level: h[1].length, inline: parseInline(h[2]) })
      i++
      continue
    }

    if (RE_HR.test(line)) {
      blocks.push({ type: 'hr' })
      i++
      continue
    }

    const compact = compactTable(line)
    if (compact) {
      lines.splice(i, 1, ...compact)
      continue
    }
    const header = tableHeader(line, lines[i + 1])
    if (header) {
      i += 2
      const rows = []
      while (i < lines.length && lines[i].includes('|')) {
        const cells = tableCells(lines[i])
        if (cells.length !== header.length || tableHeader(lines[i], lines[i + 1])) break
        rows.push(cells.map(parseInline))
        i++
      }
      blocks.push({ type: 'table', header: header.map(parseInline), rows })
      continue
    }

    const ol = line.match(RE_OL)
    if (ol) {
      const items = []
      while (i < lines.length) {
        const m = lines[i].match(RE_OL)
        if (m) {
          items.push(parseInline(m[2]))
          i++
          continue
        }
        // 列表项之间经常夹空行，只要空行后还是列表项就接着算同一条列表
        if (!lines[i].trim()) {
          const j = skipBlank(lines, i)
          if (j < lines.length && RE_OL.test(lines[j])) {
            i = j
            continue
          }
        }
        break
      }
      blocks.push({ type: 'ol', start: Number(ol[1]) || 1, items })
      continue
    }

    const ul = line.match(RE_UL)
    if (ul) {
      const items = []
      while (i < lines.length) {
        const m = lines[i].match(RE_UL)
        if (m) {
          items.push(parseInline(m[1]))
          i++
          continue
        }
        if (!lines[i].trim()) {
          const j = skipBlank(lines, i)
          if (j < lines.length && RE_UL.test(lines[j])) {
            i = j
            continue
          }
        }
        break
      }
      blocks.push({ type: 'ul', items })
      continue
    }

    // 普通段落：把连续的非空、非特殊行拼成一段
    const buf = []
    while (i < lines.length) {
      const l = lines[i]
      if (!l.trim() || RE_H.test(l) || RE_OL.test(l) || RE_UL.test(l) ||
          RE_FENCE.test(l) || RE_HR.test(l) || tableHeader(l, lines[i + 1]) || compactTable(l)) break
      buf.push(l)
      i++
    }
    if (buf.length) blocks.push({ type: 'p', inline: parseInline(buf.join('\n')) })
    else i++ // 兜底，别死循环
  }

  return blocks
}
