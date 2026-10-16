// The complete relation document is authoritative; the canvas is only a filtered projection.
export type RelationCell = Record<string, any>
export interface RelationField {
  id: string
  field_name: string
  custom_comment?: string | null
  comment?: string | null
  field_type?: string
  checked?: boolean
  missing?: boolean
}
export type FieldMode = 'noted' | 'all' | 'related'
export interface LayoutTable {
  id: string
  height: number
  ports: string[]
}

// A spanning forest makes cycles safe; a high-degree hub anchors each component.
// Balance whole branches on both sides, keeping connected descendants in adjacent
// columns. Subtree heights include the visible field rows, so cards cannot overlap.
export function layoutRelations(tables: LayoutTable[], edges: RelationCell[], width = 300) {
  const byId = new Map(tables.map((table) => [table.id, table]))
  const neighbors = new Map(tables.map((table) => [table.id, new Set<string>()]))
  for (const edge of edges) {
    const a = keyOf(edge.source?.cell),
      b = keyOf(edge.target?.cell)
    if (a !== b && byId.has(a) && byId.has(b)) {
      neighbors.get(a)!.add(b)
      neighbors.get(b)!.add(a)
    }
  }
  const compare = (a: string, b: string) => a.localeCompare(b)
  const portOrder = (a: string, b: string) => {
    let best = Number.MAX_SAFE_INTEGER
    for (const edge of edges) {
      const [source, target] =
        keyOf(edge.source?.cell) === a ? [edge.source, edge.target] : [edge.target, edge.source]
      if (keyOf(source?.cell) === a && keyOf(target?.cell) === b) {
        const index = byId.get(a)!.ports.indexOf(keyOf(source.port))
        if (index >= 0) best = Math.min(best, index)
      }
    }
    return best
  }
  const ordered = (parent: string, ids: Iterable<string>) =>
    [...ids].sort((a, b) => portOrder(parent, a) - portOrder(parent, b) || compare(a, b))
  const remaining = new Set([...byId.keys()].sort(compare))
  const positions: Record<string, { x: number; y: number }> = {}
  const gapY = 64,
    stepX = width + 180
  let componentY = 40
  while (remaining.size) {
    const root = [...remaining].sort(
      (a, b) => neighbors.get(b)!.size - neighbors.get(a)!.size || compare(a, b)
    )[0]
    const children = new Map<string, string[]>(),
      queue = [root]
    remaining.delete(root)
    for (let i = 0; i < queue.length; i++) {
      const parent = queue[i],
        next: string[] = []
      for (const id of ordered(parent, neighbors.get(parent)!))
        if (remaining.delete(id)) {
          next.push(id)
          queue.push(id)
        }
      children.set(parent, next)
    }
    const heights = new Map<string, number>()
    for (const id of [...queue].reverse()) {
      const descendants = children.get(id)!
      const sum =
        descendants.reduce((height, child) => height + heights.get(child)!, 0) +
        Math.max(0, descendants.length - 1) * gapY
      heights.set(id, Math.max(byId.get(id)!.height, sum))
    }
    const sides: string[][] = [[], []],
      totals = [0, 0]
    for (const id of [...children.get(root)!].sort(
      (a, b) => heights.get(b)! - heights.get(a)! || compare(a, b)
    )) {
      const side = totals[0] <= totals[1] ? 0 : 1
      if (sides[side].length) totals[side] += gapY
      sides[side].push(id)
      totals[side] += heights.get(id)!
    }
    const extent = Math.max(byId.get(root)!.height, ...totals)
    const local: Record<string, { x: number; y: number }> = {
      [root]: { x: 0, y: (extent - byId.get(root)!.height) / 2 },
    }
    const place = (id: string, depth: number, top: number, side: number) => {
      const height = heights.get(id)!,
        descendants = children.get(id)!
      local[id] = { x: side * depth * stepX, y: top + (height - byId.get(id)!.height) / 2 }
      const total =
        descendants.reduce((sum, child) => sum + heights.get(child)!, 0) +
        Math.max(0, descendants.length - 1) * gapY
      let childY = top + (height - total) / 2
      for (const child of descendants) {
        place(child, depth + 1, childY, side)
        childY += heights.get(child)! + gapY
      }
    }
    sides.forEach((branch, index) => {
      let top = (extent - totals[index]) / 2
      for (const id of ordered(root, branch)) {
        place(id, 1, top, index === 0 ? -1 : 1)
        top += heights.get(id)! + gapY
      }
    })
    // Align field endpoints, rather than card centres. Process columns outwards
    // from the hub and reserve each card's full height to avoid overlaps.
    const columns = [...new Set(Object.values(local).map((point) => point.x))]
      .filter((x) => x !== 0)
      .sort((a, b) => Math.abs(a) - Math.abs(b) || a - b)
    for (const x of columns) {
      const ids = queue
        .filter((id) => local[id].x === x)
        .sort((a, b) => local[a].y - local[b].y || compare(a, b))
      let bottom = -Infinity
      for (const id of ids) {
        const targets: number[] = []
        for (const edge of edges) {
          const [own, other] =
            keyOf(edge.source?.cell) === id
              ? [edge.source, edge.target]
              : [edge.target, edge.source]
          const otherId = keyOf(other?.cell)
          if (
            keyOf(own?.cell) !== id ||
            !local[otherId] ||
            Math.abs(local[otherId].x) >= Math.abs(x)
          )
            continue
          const ownIndex = byId.get(id)!.ports.indexOf(keyOf(own.port))
          const otherIndex = byId.get(otherId)!.ports.indexOf(keyOf(other.port))
          if (ownIndex >= 0 && otherIndex >= 0)
            targets.push(local[otherId].y + (otherIndex - ownIndex) * 48)
        }
        targets.sort((a, b) => a - b)
        const desired = targets.length ? targets[Math.floor(targets.length / 2)] : local[id].y
        local[id].y = Math.max(desired, bottom)
        bottom = local[id].y + byId.get(id)!.height + gapY
      }
    }
    const minY = Math.min(...Object.values(local).map((point) => point.y))
    const maxY = Math.max(...queue.map((id) => local[id].y + byId.get(id)!.height))
    const minX = Math.min(...Object.values(local).map((point) => point.x))
    for (const [id, point] of Object.entries(local))
      positions[id] = { x: point.x - minX + 40, y: point.y - minY + componentY }
    componentY += maxY - minY + 140
  }
  return positions
}

export function edgeSides(edge: RelationCell, positions: Record<string, { x: number; y: number }>) {
  const a = positions[keyOf(edge.source?.cell)],
    b = positions[keyOf(edge.target?.cell)]
  if (a && b && a.x > b.x) return { source: 'left', target: 'right' } as const
  if (a && b && a.x === b.x) return { source: 'right', target: 'right' } as const
  return { source: 'right', target: 'left' } as const
}
export const keyOf = (value: unknown) => String(value ?? '')
// Explicit vertices keep segment handles and rendered bends in the same order.
// An automatic router would insert extra bends while a user drags a segment.
export function relationVertices(edge: RelationCell, source: { x: number; y: number }, target: { x: number; y: number }) {
  if (edge.data?.manualPath || edge.vertices?.length) return edge.vertices || []
  if (edge.data?.lineStyle === 'straight' || source.y === target.y) return []
  const x = source.x === target.x ? source.x + 60 : (source.x + target.x) / 2
  return [{ x, y: source.y }, { x, y: target.y }]
}
export const portsOf = (node: RelationCell): RelationCell[] =>
  Array.isArray(node.ports) ? node.ports : node.ports?.items || []

export function relationKey(edge: RelationCell): string {
  return [edge.source, edge.target]
    .map((end) => JSON.stringify([keyOf(end?.cell), keyOf(end?.port)]))
    .sort()
    .join('|')
}

export function relatedIds(tableId: string, edges: RelationCell[]): Set<string> {
  return new Set(
    edges.flatMap((edge) =>
      [edge.source, edge.target]
        .filter((end) => keyOf(end?.cell) === tableId)
        .map((end) => keyOf(end.port))
    )
  )
}

// Preserve removed endpoints so opening/filtering/saving never silently drops a relation.
export function completeFields(
  node: RelationCell,
  latest: RelationField[],
  edges: RelationCell[]
): RelationField[] {
  const fields = latest.map((field) => ({ ...field, id: keyOf(field.id) }))
  const ids = new Set(fields.map((field) => field.id))
  const old = new Map(portsOf(node).map((port) => [keyOf(port.id), port]))
  for (const id of relatedIds(keyOf(node.id), edges)) {
    if (!ids.has(id)) {
      fields.push({
        id,
        field_name: old.get(id)?.attrs?.portNameLabel?.text || id,
        missing: true,
      })
    }
  }
  return fields
}

export function visibleFields(
  fields: RelationField[],
  edges: RelationCell[],
  tableId: string,
  mode: FieldMode
): RelationField[] {
  const related = relatedIds(tableId, edges)
  return fields.filter(
    (field) =>
      mode === 'all' ||
      related.has(field.id) ||
      (mode === 'noted' && !!field.custom_comment?.trim())
  )
}

export function serializeRelations(
  nodes: RelationCell[],
  edges: RelationCell[],
  fields: Record<string, RelationField[]>
): RelationCell[] {
  return [
    ...nodes.map((node) => {
      const oldPorts = new Map(portsOf(node).map((port) => [keyOf(port.id), port]))
      return {
        ...node,
        ports: completeFields(node, fields[keyOf(node.id)] || [], edges).map((field) => ({
          ...oldPorts.get(field.id),
          id: field.id,
          group: 'list',
          attrs: {
            ...oldPorts.get(field.id)?.attrs,
            portNameLabel: { text: field.field_name },
            portTypeLabel: { text: field.field_type || '' },
          },
        })),
      }
    }),
    ...edges,
  ]
}

// Portable backups contain names, not installation-specific database IDs.
export function exportRelations(
  nodes: RelationCell[],
  edges: RelationCell[],
  tables: RelationCell[],
  fields: Record<string, RelationField[]>
) {
  const tableName = (id: string) => {
    const table = tables.find((t) => keyOf(t.id) === id)
    if (!table?.table_name) throw new Error('存在已移除的表，请修复关联后再导出')
    return table.table_name as string
  }
  const endpoint = (end: any) => {
    const id = keyOf(end?.cell)
    const field = fields[id]?.find((f) => keyOf(f.id) === keyOf(end?.port))
    if (!field || field.missing) throw new Error('存在缺失字段，请修复关联后再导出')
    return { table: tableName(id), field: field.field_name }
  }
  return {
    format: 'sqlbot-relations',
    version: 1,
    tables: nodes.map((n) => ({
      name: tableName(keyOf(n.id)),
      position: n.position || { x: 0, y: 0 },
    })),
    relations: edges.map((e) => ({
      source: endpoint(e.source),
      target: endpoint(e.target),
      vertices: e.vertices || [],
      lineStyle: e.data?.lineStyle || 'orthogonal',
      manualPath: !!e.data?.manualPath,
    })),
  }
}

export function importRelations(
  input: any,
  tables: RelationCell[],
  fields: Record<string, RelationField[]>
) {
  if (
    input?.format !== 'sqlbot-relations' ||
    input.version !== 1 ||
    !Array.isArray(input.tables) ||
    !Array.isArray(input.relations)
  )
    throw new Error('不是支持的表关联文件（版本 1）')
  if (input.tables.length > 1000 || input.relations.length > 10000) throw new Error('关联文件过大')
  const findTable = (name: unknown) => {
    const matches = tables.filter((t) => typeof name === 'string' && t.table_name === name)
    if (matches.length !== 1) throw new Error(`表缺失或重名：${String(name)}`)
    return keyOf(matches[0].id)
  }
  const seenTables = new Set<string>()
  const nodes = input.tables.map((t: any) => {
    const id = findTable(t?.name)
    if (seenTables.has(id)) throw new Error(`表重复：${t.name}`)
    seenTables.add(id)
    if (
      !Number.isFinite(t.position?.x) ||
      !Number.isFinite(t.position?.y) ||
      Math.abs(t.position.x) > 1e6 ||
      Math.abs(t.position.y) > 1e6
    )
      throw new Error('布局坐标无效')
    return { id, position: { x: t.position.x, y: t.position.y } }
  })
  const endpoint = (end: any) => {
    const id = findTable(end?.table)
    if (!seenTables.has(id)) throw new Error(`关联表未在布局中声明：${end?.table}`)
    const matches = (fields[id] || []).filter((f) => f.field_name === end?.field && !f.missing)
    if (matches.length !== 1) throw new Error(`字段缺失或重名：${end?.table}.${end?.field}`)
    return { cell: id, port: keyOf(matches[0].id) }
  }
  const seen = new Set<string>()
  const edges = input.relations.map((r: any, index: number) => {
    const vertices = r.vertices ?? []
    if (
      !Array.isArray(vertices) ||
      vertices.length > 1000 ||
      vertices.some(
        (p: any) =>
          !Number.isFinite(p?.x) ||
          !Number.isFinite(p?.y) ||
          Math.abs(p.x) > 1e6 ||
          Math.abs(p.y) > 1e6
      )
    )
      throw new Error('连线折点坐标无效')
    if (r.lineStyle != null && !['straight', 'orthogonal'].includes(r.lineStyle))
      throw new Error('连线样式无效')
    const edge = {
      id: `import-${index}`,
      shape: 'edge',
      source: endpoint(r?.source),
      target: endpoint(r?.target),
      vertices: vertices.map((p: any) => ({ x: p.x, y: p.y })),
      data: { lineStyle: r.lineStyle || 'orthogonal', manualPath: r.manualPath === true },
    }
    if (edge.source.cell === edge.target.cell) throw new Error('关联必须连接两张不同的表')
    const key = relationKey(edge)
    if (seen.has(key)) throw new Error('文件包含重复关联')
    seen.add(key)
    return edge
  })
  return { nodes, edges }
}
