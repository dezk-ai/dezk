/* Memoized Admin tab panels shared by the embedded Admin/People page. */
import {memo, useEffect, useMemo, useRef, useState, type RefObject} from 'react';
import {ActivitySettings, type ActivitySnapshot} from '../activity-settings';
import type {Bootstrap, ModelSelectionDetail, PeoplePanelProps, SettingsTabProps} from '../app-types';
import {Overview, People, type CompanySnapshot} from '../company';
import {CompanyPluginsView, type PluginSnapshot} from '../company-plugins';
import {Catalog, type CatalogSnapshot} from '../connector-catalog';
import {Groups, type GroupsSnapshot} from '../groups';
import {ModelsPage, type SetupSnapshot} from '../model-setup';
import type {Snapshot as ModelsSnapshot} from '../models';
import {Network, type NetworkSnapshot} from '../network';
import type {Tab} from '../route';
import {Security} from '../security';
import {Slot, useSlot} from '../slots';
import {VoiceSettingsShell, type VoiceSnapshot} from '../voice-settings';

function ModelSelectionDetails({detail}: {detail: ModelSelectionDetail}) {
  return <details><summary>Technical details</summary>{detail.default
    ? <><p className="eyebrow">CURRENT SELECTION</p><p className="muted" id="model-selection-default">{detail.text}</p></>
    : <><p className="eyebrow">CURRENT SELECTION · REVISION {detail.revision}</p><table className="audit-table"><tbody>
      <tr><th>Transport</th><td>{detail.transport}</td></tr>
      <tr><th>Selected</th><td>{detail.selected_at} by {detail.selected_by}</td></tr></tbody></table></>}
  </details>;
}

const noop = () => {};
const MemoOverview = memo(Overview);
const MemoPeople = memo(People);
const MemoGroups = memo(Groups);
const MemoModelsPage = memo(ModelsPage);
const MemoVoiceSettingsShell = memo(VoiceSettingsShell);
const MemoCatalog = memo(Catalog);
const MemoCompanyPluginsView = memo(CompanyPluginsView);
const MemoNetwork = memo(Network);
const MemoActivitySettings = memo(ActivitySettings);
const MemoSecurity = memo(Security);

export type AdminMainPanelsProps = {
  data: Bootstrap;
  csrf: string;
  open: boolean;
  tab: Tab;
  companyTabs: Tab[];
  settingsNotices: readonly (readonly [string, string])[];
  settingsSlot: ReturnType<typeof useSlot>;
  onSetTab: (tab: Tab) => void;
  mainRef: RefObject<HTMLDivElement | null>;
  titleRef: RefObject<HTMLHeadingElement | null>;
};

export const AdminMainPanels = memo(function AdminMainPanels({
  data, csrf, open, tab, companyTabs, settingsNotices, settingsSlot, onSetTab, mainRef, titleRef,
}: AdminMainPanelsProps) {
  const {shell, member, notices, snapshots} = data;
  const hasOverview = companyTabs.includes('overview');
  const activeLabel = shell.company_tab_labels[tab] ?? tab;
  const [signedOut, setSignedOut] = useState(false);
  const mountedTabsRef = useRef(new Set<Tab>());
  useEffect(() => {
    const onSignedOut = () => {
      mountedTabsRef.current.clear();
      setSignedOut(true);
    };
    window.addEventListener('platform-signed-out', onSignedOut);
    return () => window.removeEventListener('platform-signed-out', onSignedOut);
  }, []);
  if (open && !signedOut) mountedTabsRef.current.add(tab);
  const isMounted = (name: Tab) => !signedOut && mountedTabsRef.current.has(name);
  const companySnapshot = snapshots.company as CompanySnapshot | undefined;
  const modelsSnapshot = snapshots.models as ModelsSnapshot | undefined;
  const setupSnapshot = snapshots.model_setup as SetupSnapshot | undefined;
  const voiceSnapshot = snapshots.voice as VoiceSnapshot | undefined;
  const catalogSnapshot = snapshots.connector_catalog as CatalogSnapshot | undefined;
  const pluginsSnapshot = snapshots.company_plugins as PluginSnapshot | undefined;
  const networkSnapshot = snapshots.network as NetworkSnapshot | undefined;
  const groupsSnapshot = snapshots.groups as GroupsSnapshot | undefined;
  const activitySnapshot = snapshots.activity as ActivitySnapshot | undefined;
  const modelsUnavailable = shell.model_selection_available === false;
  const modelsChosen = Boolean(modelsSnapshot?.selected);
  const modelsSaved = useMemo(() => (
    <section className="model-current" aria-label="Saved company default">
      <p className="muted">Choose the fallback model for {member?.organization}. Groups can set another default. Members with a choice can select another allowed model for each agent.</p>
      <p className="model-review" id="model-review-current"><strong>Review model:</strong> {shell.models_review_label
        ? `${shell.models_review_label}. It checks agent commands and connector actions; a security administrator changes it in People › Groups.`
        : 'None selected. A security administrator chooses one in People › Groups.'}</p>
      {modelsUnavailable && <p id="model-selection-unavailable" className="model-choice-warning" role="status">The saved company default is unavailable. Choose an available model for agents that follow this default.</p>}
      {shell.model_selection_detail && <ModelSelectionDetails detail={shell.model_selection_detail}/>}
    </section>
  ), [member?.organization, shell.models_review_label, modelsUnavailable, shell.model_selection_detail]);
  const modelsSavedStatus = useMemo(
    () => ({text: shell.models_current_label || 'No model selected', tone: (modelsUnavailable || !modelsChosen ? 'warn' : 'ok') as 'warn' | 'ok'}),
    [shell.models_current_label, modelsUnavailable, modelsChosen],
  );
  const securitySnapshot = snapshots.security as {api: string} | undefined;
  return <div className="admin-main" ref={mainRef}>
    <div className="admin-page-head">
      <h3 id="admin-page-title" ref={titleRef} tabIndex={-1}>{activeLabel}</h3>
    </div>
    {/* An extension's notice for this page (the data of its settings.tab entry). */}
    {settingsNotices.map(([id, text]) => <p key={id} className="notice" id={`${id}-notice`} role="status">{text}</p>)}
    {notices.settings && <p className="muted settings-notice" role="status">{notices.settings}</p>}
    {/* Overview stays mounted even when only People/Groups are offered so #company-people-view stays bound. */}
    <section id="settings-overview-tab" className="tab-panel"
      role={hasOverview ? 'tabpanel' : undefined}
      aria-labelledby={hasOverview ? 'admin-tab-overview' : undefined}
      hidden={!hasOverview || tab !== 'overview'}><div id="company-overview-view">
        {hasOverview && isMounted('overview') && companySnapshot && <MemoOverview data={companySnapshot}/>}
      </div></section>
    {companyTabs.includes('models') && <section id="settings-models-tab" className="tab-panel" role="tabpanel" aria-labelledby="admin-tab-models" hidden={tab !== 'models'}>
      <div className="model-access-help">
        <p>Register multiple models here. Set one company default, then use People › Groups to give members a choice of models for each agent.</p>
        {companyTabs.includes('groups') && <button type="button" className="secondary small-button" onClick={() => onSetTab('groups')}>Set group model choices</button>}
      </div>
      <div id="model-setup-view">
        {isMounted('models') && modelsSnapshot && <MemoModelsPage models={modelsSnapshot} setup={setupSnapshot}
          savedStatus={modelsSavedStatus} saved={modelsSaved} csrf={csrf}/>}
      </div>
    </section>}
    {companyTabs.includes('voice') && <section id="settings-voice-tab" className="tab-panel" role="tabpanel" aria-labelledby="admin-tab-voice" hidden={tab !== 'voice'}><div id="voice-settings-view">
      {isMounted('voice') && voiceSnapshot && <MemoVoiceSettingsShell initial={voiceSnapshot} csrf={csrf}/>}
    </div></section>}
    {companyTabs.includes('connectors') && <section id="settings-connectors-tab" className="tab-panel" role="tabpanel" aria-labelledby="admin-tab-connectors" hidden={tab !== 'connectors'}><div id="connector-catalog-view">
      {isMounted('connectors') && catalogSnapshot && <MemoCatalog initial={catalogSnapshot} csrf={csrf}/>}
    </div></section>}
    {companyTabs.includes('skills') && <section id="settings-skills-tab" className="tab-panel" role="tabpanel" aria-labelledby="admin-tab-skills" hidden={tab !== 'skills'}><p className="admin-skills-manage"><a className="admin-external-link" href="/skills/?scope=company&manage=1" target="_blank" rel="noopener noreferrer">Manage company skills</a></p><div id="company-plugins-view">
      {isMounted('skills') && pluginsSnapshot && <MemoCompanyPluginsView data={pluginsSnapshot} csrf={csrf}/>}
    </div></section>}
    {companyTabs.includes('network') && <section id="settings-network-tab" className="tab-panel" role="tabpanel" aria-labelledby="admin-tab-network" hidden={tab !== 'network'}>
      {notices.network && <p className="muted settings-notice" role="status">{notices.network}</p>}<div id="network-view">
        {isMounted('network') && networkSnapshot && <MemoNetwork data={networkSnapshot} csrf={csrf}/>}
      </div></section>}
    {/* An extension's Admin tabs (slot settings.tab), each where the shell lists its tab. */}
    {settingsSlot.filter(entry => companyTabs.includes(entry.id as Tab)).map(entry =>
      <section key={entry.id} id={`settings-${entry.id}-tab`} className="tab-panel" role="tabpanel" aria-labelledby={`admin-tab-${entry.id}`} hidden={tab !== entry.id}>
        {entry.render?.({active: open && tab === entry.id, shell} satisfies SettingsTabProps)}</section>)}
    {companyTabs.includes('people') && <section id="settings-people-tab" className="tab-panel" role="tabpanel" aria-labelledby="admin-tab-people" hidden={tab !== 'people'}><div id="company-people-view">
      {isMounted('people') && companySnapshot?.people && <MemoPeople data={companySnapshot.people} csrf={csrf}/>}
    </div>
      <Slot name="people.panel" props={{place: 'invitation', account: data.account, csrf} satisfies PeoplePanelProps}/></section>}
    {companyTabs.includes('groups') && <section id="settings-groups-tab" className="tab-panel" role="tabpanel" aria-labelledby="admin-tab-groups" hidden={tab !== 'groups'}><div id="company-groups-view">
      {isMounted('groups') && groupsSnapshot && <MemoGroups data={groupsSnapshot} csrf={csrf}/>}
    </div></section>}
    {companyTabs.includes('activity') && <section id="settings-activity-tab" className="tab-panel" role="tabpanel" aria-labelledby="admin-tab-activity" hidden={tab !== 'activity'}><div id="activity-settings-view">
      {isMounted('activity') && activitySnapshot && <MemoActivitySettings initial={activitySnapshot} csrf={csrf}/>}
    </div></section>}
    {companyTabs.includes('security') && <section id="settings-security-tab" className="tab-panel" role="tabpanel" aria-labelledby="admin-tab-security" hidden={tab !== 'security'}><div id="company-security-view">
      {isMounted('security') && securitySnapshot && <MemoSecurity api={securitySnapshot.api} csrf={csrf} initialNotice="" initialError="" onReady={noop} embedded/>}
    </div></section>}
  </div>;
});
