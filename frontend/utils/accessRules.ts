// Pure helpers for the connection "Access rules" editor
// (components/datasources/ConnectionAccessRules.vue). The policy shape mirrors
// the backend's ConnectionCompanyPolicy (app/data_sources/fabric_company_rls.py):
//
//   rule.company_column  null      -> every row (no row filter)
//   rule.row_attribute   set       -> rows where the column matches a member property
//   rule.row_values      a list    -> rows where the column holds a value listed
//                                     here for the reader ({readers, values}[])
//   otherwise                      -> rows granted to the member in the grant table
//   rule.columns         null      -> every column; otherwise a closed list:
//                                     null = everyone, {source, values} = matching
//                                     members, string[] = those emails (legacy).
//
// While rules are live, a table without a rule is hidden from everyone, unless
// the default rule covers it:
//
//   default_rule.filter_columns  a table with one of these columns (first match)
//                                shows the rows granted in the grant table
//   default_rule.without_column  'hidden' or 'all_rows' for tables with none
//   default_rule.hidden          tables kept hidden whatever the default says
//
// An explicit rule in `tables` always wins. The backend resolves the default
// against the indexed catalog (expand_policy), so only it knows each table's
// effective status; the coverage endpoint returns it per row.

export type ColumnMatch = { source: string, values: string[] }
// One entry of a "listed values" rule: these readers see these values.
export type RowValueEntry = { readers: ColumnMatch, values: string[] }
export type ColumnAccess = null | string[] | ColumnMatch
export type AccessRule = {
  table: string
  company_column: string | null
  source: string | null
  row_attribute: string | null
  row_values?: RowValueEntry[] | null
  columns: Record<string, ColumnAccess> | null
}
export type DefaultRule = {
  filter_columns: string[]
  without_column: 'hidden' | 'all_rows'
  hidden: string[]
}
// A user, group or role that sees every row of every row-filtered table.
// Column limits, hidden tables and the grant table still apply to them.
export type ExemptionType = 'user' | 'group' | 'role'
export type RowExemption = { principal_type: ExemptionType, principal_id: string }
export type AccessPolicy = {
  reader_source: 'entra' | 'verified_email'
  tenant_id: string | null
  grants_table: string | null
  grant_principal: string
  employee_column: string | null
  company_column: string | null
  source_column: string | null
  inventory: string[]
  tables: AccessRule[]
  default_rule: DefaultRule | null
  row_exemptions: RowExemption[]
}

export type RowMode = 'all' | 'property' | 'listed' | 'grant'
export type ColumnMode = 'everyone' | 'hidden' | 'match'
export type TableStatus = 'protected' | 'unpublished' | 'hidden' | 'open' | 'lookup'
  | 'own' | 'default' | 'allRows' | 'excluded' | 'attention'
// Where the backend says a table's access comes from under the draft.
export type CoverageStatus = 'rule' | 'default' | 'all_rows' | 'hidden' | 'excluded' | 'conflict' | 'lookup' | 'none'
export type Problem = { field: string, key: string }

export function emptyPolicy(): AccessPolicy {
  return {
    reader_source: 'verified_email', tenant_id: null, grants_table: null, grant_principal: 'user.email',
    employee_column: null, company_column: null, source_column: null, inventory: [], tables: [],
    default_rule: null, row_exemptions: [],
  }
}

export function normalizeDefaultRule(value: Partial<DefaultRule> | null | undefined): DefaultRule | null {
  if (!value) return null
  return {
    filter_columns: [...(value.filter_columns || [])],
    without_column: value.without_column === 'all_rows' ? 'all_rows' : 'hidden',
    hidden: [...(value.hidden || [])].sort(),
  }
}

// Turning the default rule on starts from the grant table's value column, the
// name most warehouses share between the grant table and the data.
export function withDefaultRule(policy: AccessPolicy, on: boolean): AccessPolicy {
  if (!on) return { ...policy, default_rule: null }
  if (policy.default_rule) return policy
  return {
    ...policy,
    default_rule: { filter_columns: policy.company_column ? [policy.company_column] : [], without_column: 'hidden', hidden: [] },
  }
}

export function setTableHidden(policy: AccessPolicy, table: string, hidden: boolean): AccessPolicy {
  if (!policy.default_rule) return policy
  const rest = policy.default_rule.hidden.filter(name => name !== table)
  return { ...policy, default_rule: { ...policy.default_rule, hidden: hidden ? [...rest, table].sort() : rest } }
}

export function normalizePolicy(value: Partial<AccessPolicy> | null | undefined): AccessPolicy {
  const base = emptyPolicy()
  if (!value) return base
  return {
    ...base,
    ...value,
    inventory: [...(value.inventory || [])],
    tables: (value.tables || []).map(rule => ({
      table: rule.table,
      company_column: rule.company_column ?? null,
      source: rule.source ?? null,
      row_attribute: rule.row_attribute ?? null,
      ...(rule.row_values != null ? { row_values: rule.row_values.map(normalizeRowValue) } : {}),
      columns: rule.columns == null ? null : { ...rule.columns },
    })),
    default_rule: normalizeDefaultRule(value.default_rule),
    row_exemptions: normalizeExemptions(value.row_exemptions),
  }
}

export function normalizeRowValue(entry: Partial<RowValueEntry> | null | undefined): RowValueEntry {
  return {
    readers: { source: entry?.readers?.source || 'user.email', values: [...(entry?.readers?.values || [])] },
    values: [...(entry?.values || [])],
  }
}

const EXEMPTION_ORDER: ExemptionType[] = ['user', 'group', 'role']
// Sorted and de-duplicated, so the order they were added in never reads as a change.
export function normalizeExemptions(value: Partial<RowExemption>[] | null | undefined): RowExemption[] {
  const seen = new Set<string>()
  const out: RowExemption[] = []
  for (const item of value || []) {
    const type = item?.principal_type
    const id = String(item?.principal_id || '')
    if (!type || !EXEMPTION_ORDER.includes(type) || !id || seen.has(type + ':' + id)) continue
    seen.add(type + ':' + id)
    out.push({ principal_type: type, principal_id: id })
  }
  return out.sort((a, b) => EXEMPTION_ORDER.indexOf(a.principal_type) - EXEMPTION_ORDER.indexOf(b.principal_type)
    || a.principal_id.localeCompare(b.principal_id))
}

export function exemptionKey(item: RowExemption): string {
  return item.principal_type + ':' + item.principal_id
}

export function withExemption(policy: AccessPolicy, item: RowExemption, on: boolean): AccessPolicy {
  const rest = policy.row_exemptions.filter(e => exemptionKey(e) !== exemptionKey(item))
  return { ...policy, row_exemptions: normalizeExemptions(on ? [...rest, item] : rest) }
}

// Stable JSON, so two policies compare equal whatever their key order.
export function stable(value: unknown): string {
  if (Array.isArray(value)) return '[' + value.map(stable).join(',') + ']'
  if (value && typeof value === 'object') {
    return '{' + Object.keys(value as object).sort()
      .map(key => JSON.stringify(key) + ':' + stable((value as Record<string, unknown>)[key])).join(',') + '}'
  }
  return JSON.stringify(value ?? null)
}

// null = every row; '' = a row filter whose column is not chosen yet.
export function rowMode(rule: AccessRule): RowMode {
  if (rule.company_column == null) return 'all'
  if (rule.row_values != null) return 'listed'
  return rule.row_attribute ? 'property' : 'grant'
}

export function withRowMode(rule: AccessRule, mode: RowMode, policy: AccessPolicy, fallbackColumn = ''): AccessRule {
  const column = rule.company_column || fallbackColumn || ''  // '' until a column is chosen
  const { row_values: listed, ...base } = rule
  if (mode === 'all') return { ...base, company_column: null, row_attribute: null, source: null }
  if (mode === 'property') {
    return { ...base, company_column: column, row_attribute: rule.row_attribute || 'user.email', source: null }
  }
  if (mode === 'listed') {
    return { ...base, company_column: column, row_attribute: null, source: null,
      row_values: listed?.length ? listed : [{ readers: { source: 'user.email', values: [] }, values: [] }] }
  }
  return {
    ...base, company_column: column, row_attribute: null,
    source: policy.source_column != null ? (rule.source || shortName(rule.table)) : null,
  }
}

export function shortName(table: string): string {
  return table.split('.').pop() || table
}

export function newRule(table: string, policy: AccessPolicy): AccessRule {
  const rule: AccessRule = { table, company_column: null, source: null, row_attribute: null, columns: null }
  return withRowMode(rule, policy.grants_table ? 'grant' : 'property', policy)
}

export function columnMode(rule: AccessRule, column: string): ColumnMode {
  if (rule.columns == null) return 'everyone'
  if (!Object.hasOwn(rule.columns, column)) return 'hidden'
  return rule.columns[column] == null ? 'everyone' : 'match'
}

export function columnMatch(rule: AccessRule, column: string): ColumnMatch {
  const access = rule.columns?.[column]
  if (Array.isArray(access)) return { source: 'user.email', values: [...access] }
  if (access && typeof access === 'object') return { source: access.source, values: [...access.values] }
  return { source: 'groups', values: [] }
}

// Setting one column's access. A rule that limits nothing goes back to
// `columns: null`, which also keeps columns added to the table later visible.
export function withColumnAccess(rule: AccessRule, allColumns: string[], column: string,
  mode: ColumnMode, match?: ColumnMatch): AccessRule {
  const known = [...new Set([...allColumns, ...Object.keys(rule.columns || {}), column])]
  const columns: Record<string, ColumnAccess> = rule.columns == null
    ? Object.fromEntries(known.map(name => [name, null]))
    : { ...rule.columns }
  if (mode === 'hidden') delete columns[column]
  else if (mode === 'everyone') columns[column] = null
  else columns[column] = match ? { source: match.source, values: [...match.values] } : columnMatch(rule, column)
  const open = known.every(name => Object.hasOwn(columns, name) && columns[name] == null)
  return { ...rule, columns: open && allColumns.length ? null : columns }
}

export function limitedColumns(rule: AccessRule, allColumns: string[]): string[] {
  if (rule.columns == null) return []
  const known = [...new Set([...allColumns, ...Object.keys(rule.columns)])]
  return known.filter(name => columnMode(rule, name) !== 'everyone')
}

export function ruleFor(policy: AccessPolicy | null | undefined, table: string): AccessRule | undefined {
  return policy?.tables.find(rule => rule.table === table)
}

function sharedSettings(policy: AccessPolicy | null | undefined) {
  if (!policy) return null
  const { tables: _tables, inventory: _inventory, default_rule: _default, row_exemptions: _exemptions, ...rest } = policy
  return rest
}

// A list row's status. Without a default rule only the draft and the live
// policy matter; with one, the backend's per-table status (and whether the
// table's effective rule changes on publish) decides.
export function rowStatus(table: string, draft: AccessPolicy, live: AccessPolicy | null,
  coverage?: { status?: CoverageStatus | null, pending?: boolean }): TableStatus {
  if (!draft.default_rule) return tableStatus(table, draft, live)
  if (coverage?.status === 'lookup' || (draft.grants_table && table === draft.grants_table && !ruleFor(draft, table))) return 'lookup'
  if (coverage?.status === 'conflict') return 'attention'
  if (coverage?.pending) return 'unpublished'
  if (ruleFor(draft, table)) return 'own'
  switch (coverage?.status) {
    case 'default': return 'default'
    case 'all_rows': return 'allRows'
    case 'excluded': return 'excluded'
    default: return 'hidden'
  }
}

export function tableStatus(table: string, draft: AccessPolicy, live: AccessPolicy | null): TableStatus {
  if (draft.grants_table && table === draft.grants_table && !ruleFor(draft, table)) return 'lookup'
  const now = ruleFor(draft, table)
  const before = ruleFor(live, table)
  if (stable(now ?? null) !== stable(before ?? null)) return 'unpublished'
  if (now && live && stable(sharedSettings(draft)) !== stable(sharedSettings(live))) return 'unpublished'
  if (now) return 'protected'
  return live ? 'hidden' : 'open'
}

export type Change = { table: string, kind: 'added' | 'changed' | 'removed' }

export function pendingChanges(draft: AccessPolicy, live: AccessPolicy | null): { tables: Change[], settings: boolean, defaultRule: boolean, exemptions: boolean } {
  const names = new Set([...draft.tables.map(r => r.table), ...(live?.tables || []).map(r => r.table)])
  const tables: Change[] = []
  for (const table of [...names].sort()) {
    const now = ruleFor(draft, table)
    const before = ruleFor(live, table)
    if (stable(now ?? null) === stable(before ?? null)) continue
    tables.push({ table, kind: !before ? 'added' : !now ? 'removed' : 'changed' })
  }
  // Shared settings only matter once there is something to publish or already live.
  const settings = (draft.tables.length > 0 || !!live) &&
    stable(sharedSettings(draft)) !== stable(sharedSettings(live ?? emptyPolicy()))
  const defaultRule = stable(draft.default_rule ?? null) !== stable(live?.default_rule ?? null)
  const exemptions = stable(normalizeExemptions(draft.row_exemptions)) !== stable(normalizeExemptions(live?.row_exemptions))
  return { tables, settings: settings && !!live, defaultRule, exemptions }
}

export function isDirty(draft: AccessPolicy, live: AccessPolicy | null): boolean {
  const { tables, settings, defaultRule, exemptions } = pendingChanges(draft, live)
  return tables.length > 0 || settings || defaultRule || exemptions
}

// Nothing left to publish: no rule and no default rule.
export function isEmptyPolicy(policy: AccessPolicy): boolean {
  return policy.tables.length === 0 && !policy.default_rule
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

// Problems with the matching settings shared by every rule. Only the grant
// lookup's fields are required, and only when a rule uses the grant table.
export function lookupProblems(policy: AccessPolicy): Problem[] {
  const problems: Problem[] = []
  if (policy.reader_source === 'entra' && !UUID.test(policy.tenant_id || '')) {
    problems.push({ field: 'tenant_id', key: 'accessRules.problems.tenant' })
  }
  if (!policy.default_rule && !policy.tables.some(rule => rowMode(rule) === 'grant')) return problems
  if (!policy.grants_table) problems.push({ field: 'grants_table', key: 'accessRules.problems.grantTable' })
  if (!policy.employee_column) problems.push({ field: 'employee_column', key: 'accessRules.problems.personColumn' })
  if (!policy.company_column) problems.push({ field: 'company_column', key: 'accessRules.problems.valueColumn' })
  if (policy.source_column === '') problems.push({ field: 'source_column', key: 'accessRules.problems.typeColumn' })
  const chosen = [policy.employee_column, policy.company_column, policy.source_column].filter(Boolean).map(v => v!.toLowerCase())
  if (new Set(chosen).size !== chosen.length) problems.push({ field: 'company_column', key: 'accessRules.problems.distinctColumns' })
  return problems
}

export function ruleProblems(rule: AccessRule, policy: AccessPolicy, allColumns: string[] = []): Problem[] {
  const problems: Problem[] = []
  const mode = rowMode(rule)
  if (mode !== 'all' && !rule.company_column) problems.push({ field: 'company_column', key: 'accessRules.problems.filterColumn' })
  if (mode === 'property' && !rule.row_attribute) problems.push({ field: 'row_attribute', key: 'accessRules.problems.property' })
  if (mode === 'listed') {
    if (!rule.row_values?.length) problems.push({ field: 'row_values', key: 'accessRules.problems.listedEmpty' })
    rule.row_values?.forEach((entry, index) => {
      if (!entry.readers.source || !entry.readers.values.length) problems.push({ field: 'row_values:' + index, key: 'accessRules.problems.listedReaders' })
      else if (!entry.values.length) problems.push({ field: 'row_values:' + index, key: 'accessRules.problems.listedValues' })
    })
  }
  if (mode === 'grant') {
    if (policy.grants_table && rule.table.toLowerCase() === policy.grants_table.toLowerCase()) {
      problems.push({ field: 'company_column', key: 'accessRules.problems.grantTableItself' })
    }
    if (policy.source_column != null && !rule.source) problems.push({ field: 'source', key: 'accessRules.problems.typeValue' })
    if (policy.source_column != null && rule.source) {
      const clash = policy.tables.find(other => other.table !== rule.table && rowMode(other) === 'grant' && other.source === rule.source)
      if (clash) problems.push({ field: 'source', key: 'accessRules.problems.typeValueTaken' })
    }
  }
  for (const [column, access] of Object.entries(rule.columns || {})) {
    if (access && !Array.isArray(access) && (!access.source || !access.values.length)) {
      problems.push({ field: 'column:' + column, key: 'accessRules.problems.columnMatch' })
    }
  }
  if (rule.columns && allColumns.length && !allColumns.some(c => columnMode(rule, c) !== 'hidden')) {
    problems.push({ field: 'columns', key: 'accessRules.problems.noColumns' })
  }
  return problems
}

export function defaultRuleProblems(policy: AccessPolicy): Problem[] {
  const rule = policy.default_rule
  if (!rule) return []
  const problems: Problem[] = []
  const valid = /^[A-Za-z_][A-Za-z0-9_]{0,127}$/
  if (!rule.filter_columns.length) problems.push({ field: 'default_columns', key: 'accessRules.problems.defaultColumn' })
  else if (!rule.filter_columns.every(name => valid.test(name))) problems.push({ field: 'default_columns', key: 'accessRules.problems.defaultColumnName' })
  else if (new Set(rule.filter_columns.map(c => c.toLowerCase())).size !== rule.filter_columns.length) {
    problems.push({ field: 'default_columns', key: 'accessRules.problems.defaultColumnTwice' })
  }
  return problems
}

export function policyProblems(policy: AccessPolicy): { table: string | null, problem: Problem }[] {
  const out: { table: string | null, problem: Problem }[] = lookupProblems(policy).map(problem => ({ table: null, problem }))
  for (const problem of defaultRuleProblems(policy)) out.push({ table: null, problem })
  for (const rule of policy.tables) {
    for (const problem of ruleProblems(rule, policy)) out.push({ table: rule.table, problem })
  }
  return out
}

export function splitValues(text: string): string[] {
  return [...new Set(text.split(/[,\n]/).map(v => v.trim()).filter(Boolean))]
}

// Members API rows carry the address on the user (membership.email is only
// set for pending invitations).
export function memberOptions(rows: unknown): { id: string, email: string, name: string }[] {
  if (!Array.isArray(rows)) return []
  const seen = new Set<string>()
  const out: { id: string, email: string, name: string }[] = []
  for (const row of rows as any[]) {
    const email = String(row?.user?.email || row?.email || '').trim()
    if (!email || seen.has(email.toLowerCase()) || !row?.user) continue
    seen.add(email.toLowerCase())
    out.push({ id: String(row.user?.id || ''), email, name: String(row.user?.name || '') })
  }
  return out.sort((a, b) => (a.name || a.email).localeCompare(b.name || b.email))
}
