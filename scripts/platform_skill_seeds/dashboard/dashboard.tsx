// Starter for a page that stays current. Copy it into pages/<slug>/page.tsx and adapt it to the contract.
import {useState} from 'react';
import {Badge, Freshness, Page, Row, Section, Stat, Table, Toggle, usePageData, type Column} from 'page-kit';

type Field = {key: string; label: string; source: string};
type Fresh = {asOf: string; stale: boolean; error?: string};
type Item = Record<string, string | number | boolean | null> & {id: string};
type Data = {
  title: string; purpose: string; updated: string; columns: Field[]; rows: Item[];
  freshness: Record<string, Fresh>; attention: {row: string; reason: string}[];
  changes: {at: string; row: string; field: string; from: string; to: string}[];
};

export default function Dashboard() {
  const data = usePageData<Data>();
  const [onlyAttention, setOnlyAttention] = useState(false);
  const flagged = new Set(data.attention.map(item => item.row));
  const stale = Object.entries(data.freshness).filter(([, fresh]) => fresh.stale);
  const rows = onlyAttention ? data.rows.filter(row => flagged.has(row.id)) : data.rows;
  const columns: Column<Item>[] = [
    {key: 'id', label: 'Item', format: (value, row) => flagged.has(row.id) ? <>{String(value)} <Badge tone="warning">Attention</Badge></> : String(value)},
    ...data.columns.map(field => ({
      key: field.key, label: data.freshness[field.key]?.stale ? `${field.label} (stale)` : field.label,
    })),
  ];
  return <Page title={data.title} description={data.purpose}>
    <Freshness asOf={data.updated}/>
    <Row>
      <Stat label="Items" value={data.rows.length}/>
      <Stat label="Need attention" value={data.attention.length} tone={data.attention.length ? 'warning' : 'good'}/>
      <Stat label="Stale fields" value={stale.length} tone={stale.length ? 'bad' : 'good'}
        note={stale.length ? stale.map(([key]) => key).join(', ') : undefined}/>
    </Row>
    {data.attention.length > 0 && <Section title="Needs attention">
      <ul>{data.attention.map(item => <li key={item.row + item.reason}><strong>{item.row}</strong>: {item.reason}</li>)}</ul>
    </Section>}
    <Section title="All items">
      <Toggle label="Only items that need attention" checked={onlyAttention} onChange={setOnlyAttention}/>
      <Table rows={rows} columns={columns} search empty="No items match."/>
    </Section>
    {data.changes.length > 0 && <Section title="Recent changes">
      <Table rows={data.changes.slice(0, 20)} columns={[{key: 'at', label: 'When', format: value => new Date(value).toLocaleString()},
        {key: 'row', label: 'Item'},
        {key: 'field', label: 'Field'}, {key: 'from', label: 'Before'}, {key: 'to', label: 'After'}]}/>
    </Section>}
  </Page>;
}
