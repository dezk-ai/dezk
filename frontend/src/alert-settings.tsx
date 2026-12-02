import {createRoot} from 'react-dom/client';
import {useEffect, useState} from 'react';
import {alertsEnabled, alertsSupported, disableAlerts, enableAlerts, renewAlerts} from './alerts';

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
  return <section id="alerts-settings" aria-labelledby="alerts-title"><p className="eyebrow" id="alerts-title">ALERTS</p>
    <p className="muted small">Get an alert on this device when an agent needs your attention. Device notifications show a brief preview; open Alerts in the navigation for the full content and history.</p>
    {alertsSupported()?<button className="secondary" type="button" disabled={busy||on===null} onClick={()=>void toggle()}>
      {on?'Turn off alerts on this device':'Turn on alerts'}</button>
      :<p className="muted small">This browser cannot show alerts. On iPhone, add the app to the Home Screen first.</p>}
    {message&&<p className="muted small" role="status">{message}</p>}
  </section>;
}

export function mountAlertSettings(container:HTMLElement, csrf:string) {
  const root=createRoot(container);
  void renewAlerts(csrf).catch(()=>{});
  root.render(<AlertSettings csrf={csrf}/>);
  return {unmount:()=>root.unmount()};
}
