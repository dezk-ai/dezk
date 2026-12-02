// Starter page for dashboard: a comparison with tabs, a filter and a chart.
// Copy it into pages/<slug>/page.tsx and adapt it to what the page shows.
import {useState} from 'react';
import {Badge, BarChart, Freshness, Page, Row, Section, Select, Stat, Table, Tabs, usePageData, type Column} from 'page-kit';

type Item = {id: string; name: string; group: string; value: number; note: string};
type Data = {title: string; purpose: string; asOf: string; unit: string; items: Item[]};

export default function Comparison() {
  const data = usePageData<Data>();
  const [tab, setTab] = useState('table');
  const [group, setGroup] = useState('All');
  const groups = ['All', ...Array.from(new Set(data.items.map(item => item.group)))];
  const items = group === 'All' ? data.items : data.items.filter(item => item.group === group);
  const total = items.reduce((sum, item) => sum + item.value, 0);
  const columns: Column<Item>[] = [
    {key: 'name', label: 'Name'}, {key: 'group', label: 'Group'},
    {key: 'value', label: data.unit, align: 'end'}, {key: 'note', label: 'Note', sortable: false},
  ];
  return <Page title={data.title} description={data.purpose}>
    {/* A snapshot says so, and says its date. */}
    <Badge tone="warning">Snapshot</Badge> <Freshness asOf={data.asOf}/>
    <Row>
      <Stat label="Items" value={items.length}/>
      <Stat label={`Total ${data.unit}`} value={total}/>
    </Row>
    <Select label="Group" value={group} onChange={setGroup} options={groups}/>
    <Tabs value={tab} onChange={setTab} tabs={[{value: 'table', label: 'Table'}, {value: 'chart', label: 'Chart'}]}/>
    {tab === 'table'
      ? <Section title="Items"><Table rows={items} columns={columns} search empty="No items match."/></Section>
      : <Section title={`${data.unit} by item`}>
          <BarChart labels={items.map(item => item.name)} series={[{label: data.unit, values: items.map(item => item.value)}]}/>
        </Section>}
  </Page>;
}
