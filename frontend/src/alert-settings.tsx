import {createRoot} from 'react-dom/client';
import {useEffect, useState} from 'react';
import {alertsEnabled, alertsSupported, disableAlerts, enableAlerts, renewAlerts} from './alerts';
import {InfoTip} from './info-tip';

export function AlertSettings({csrf}: {csrf:string}) {
  const [on,setOn] = useState<boolean|null>(null);
  const [busy,setBusy] = useState(false);
  const [message,setMessage] = useState('');
  useEffect(()=>{alertsEnabled().then(setOn).catch(()=>setOn(false));},[]);
  async function toggle() {
    setBusy(true);setMessage('');
    try {
      if (on) {await disableAlerts(csrf);setOn(false);setMessage('Alerts are off on this device.');}
      else {
        const problem=await enableAlerts(csrf);
        if (problem) setMessage(problem);
        else {setOn(true);setMessage('Alerts are on for agent alerts and events that need your attention.');}
      }
    } catch {setMessage('Alerts could not be changed. Try again.');}
    finally {setBusy(false);}
  }
  return <section id="alerts-settings" className="account-section settings-group" aria-labelledby="alerts-title">
    <h4 id="alerts-title" className="voice-group-title">Device alerts</h4>
    <div className="voice-card">
      <div className="voice-row">
        <div className="voice-row-info">
          <span className="voice-row-label-line">
            <span className="voice-row-title">Push alerts</span>
            <InfoTip text="Get an alert on this device when an agent needs your attention. Device notifications show a brief preview; open Alerts in the navigation for the full content and history."/>
          </span>
        </div>
        <div className="voice-row-control voice-row-control-nowrap">
          {alertsSupported()
            ? <button className="voice-pill-btn" type="button" disabled={busy||on===null} onClick={()=>void toggle()}>
                {on?'Turn off alerts on this device':'Turn on alerts'}</button>
            : <span className="voice-inline-status">Unavailable in this browser</span>}
        </div>
      </div>
    </div>
    {!alertsSupported()&&<p className="muted small">On iPhone, add the app to the Home Screen first.</p>}
    {message&&<p className="muted small settings-status" role="status">{message}</p>}
  </section>;
}

export function mountAlertSettings(container:HTMLElement, csrf:string) {
  const root=createRoot(container);
  void renewAlerts(csrf).catch(()=>{});
  root.render(<AlertSettings csrf={csrf}/>);
  return {unmount:()=>root.unmount()};
}
