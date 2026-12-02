export function DezkMark({className = ''}: {className?: string}) {
  return <span className={`dezk-mark ${className}`.trim()} aria-hidden="true"/>;
}

export function DezkBrand({className = ''}: {className?: string}) {
  return <span className={`dezk-brand ${className}`.trim()}><DezkMark/><span>Dezk</span></span>;
}
