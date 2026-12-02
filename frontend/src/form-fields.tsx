import {useState} from 'react';

export type Team = {id: string; name: string};

export function Csrf({value}: {value: string}) {return <input type="hidden" name="csrfmiddlewaretoken" value={value}/>;}

// The audience fieldset posts `audience` (everyone or teams) and one `teams`
// value per checked active group. A stored group that is no longer active has
// no checkbox, so saving drops it; the notice says so before the admin saves.
export function AudienceFieldset({legend, company, teams, audience: initial, selected = [], teamsId, teamsClass}: {
  legend: string; company: string; teams: Team[]; audience: string; selected?: string[]; teamsId?: string; teamsClass?: string}) {
  const [audience, setAudience] = useState(initial);
  const retired = selected.some(id => !teams.some(team => team.id === id));
  return <fieldset><legend>{legend}</legend>
    <label className="check"><input type="radio" name="audience" value="everyone" checked={audience === 'everyone'} onChange={() => setAudience('everyone')}/> Everyone in {company}</label>
    <label className="check"><input type="radio" name="audience" value="teams" checked={audience === 'teams'} onChange={() => setAudience('teams')}/> Selected groups</label>
    {audience === 'teams' && <div id={teamsId} className={teamsClass}>{teams.map(team => <label className="check" key={team.id}><input type="checkbox" name="teams" value={team.id} defaultChecked={selected.includes(team.id)}/> {team.name}</label>)}
      {!teams.length && <p className="muted small">No active groups. Create one in People before assigning group access.</p>}
      {retired && <p className="muted small">A removed group is still assigned here and applies to no one. It is left out when you save; choose current groups or everyone.</p>}
    </div>}
  </fieldset>;
}
