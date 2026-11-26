const LABELS = { ft: 'France Travail', llm: 'IA locale', imap: 'Alertes email' }

// État des connexions : vert = prêt, rouge = à corriger, orange = impossible de vérifier.
// La boîte mail n'apparaît que si les alertes email sont activées.
export default function Checks({ checks, loading, onRecheck }) {
  const keys = ['ft', 'llm', ...(checks?.imap && checks.imap.state !== 'off' ? ['imap'] : [])]
  return (
    <div className="chk">
      <ul>
        {keys.map((k) => {
          const c = checks?.[k]
          const wait = loading || !c
          return (
            <li key={k}>
              <i className={`dot ${wait ? 'wait' : c.state}`} aria-hidden="true" />
              <b>{LABELS[k]}</b>
              <span>{wait ? 'Vérification…' : c.message}</span>
            </li>
          )
        })}
      </ul>
      <button className="lnk" onClick={onRecheck} disabled={loading}>Revérifier</button>
    </div>
  )
}
