// docs/editions.md (amendment of 2026-11-26): first, so the extension registers its slot entries before a page reads a slot.
// The bundle's global also carries the extension's own page functions; the open edition has none.
import '@extensions/chat';
export * from '@extensions/chat';
export {mount} from './chat-mount';
export {mountComposer} from './composer';
// Loaded for its effect: it starts the activity heartbeat when the page carries its marker.
import './activity';
// Loaded for its effect: it applies the remembered sidebar sections on both clients.
import './rail-sections';

export {mountBots} from './bots';
export {mountJobs} from './jobs';
export {mountRoutines} from './routines';
export {mountSkills} from './skills';

export {mountConnections} from './connections';


export {mountCompany} from './company';
export {mountSecurity} from './security';
export {mountConnectorCatalog} from './connector-catalog';
export {mountCompanyPlugins} from './company-plugins';
export {mountNetwork} from './network';
export {mountModelsPage} from './model-setup';
export {mountGroups} from './groups';
export {setFeatures} from './features';
// docs/editions.md (amendment of 2026-11-26): a page or a test harness that mounts a view without startApp records its
// offered slot entries.
export {offerSlots} from './slots';
export {mountRoomShell} from './rooms';
export {mountDesktopControls} from './desktop';
export {mountAuthShell, mountRememberChoice, mountSessionRecovery} from './auth';
export {startChat} from './chat-controller';
export {startDesktop} from './desktop-controller';
export {setAgentLookup} from './agent-directory';
export {startApp} from './app';
// ADR 0224: the shell's answer on interactive pages; app.tsx sets it at start.
export {setPagesAllowed} from './page-preview';
export {printPageFrame, sanitizePageCssResult, sanitizePageSnapshot, sanitizePageSnapshotResult} from './page-print';
// ADR 0305: the shell's company browser voice setting; app.tsx sets it at start.
export {setReadAloudCompany, mountReadAloudSettings, resumeSteeredReply} from './read-aloud';
export {setDictation, setWakeWordPolicy, mountDictationSettings} from './dictation';
export {setStreamingDictation} from './speech-stream';
export {mountVoiceSettings} from './voice-settings';
export {mountAlertCenter} from './alert-center';
export {mountAlertSettings} from './alert-settings';
export {mountSharedFile} from './shared-file';
export {resolveAlert} from './alerts';
export {mountVmRecovery} from './vm-recovery';
export {wireMobileNavigation} from './navigation';

export {mountAssistantShell} from './admin-assistant';
export {mountToastStack} from './toast-stack';
export {clearToasts} from './toast';
