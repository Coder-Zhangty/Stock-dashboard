import { ChartNoAxesCombined, ShieldCheck } from 'lucide-react'
import type { ReactNode } from 'react'
import './account.css'

export function AccountHeading({ title, description, id, page = false }: { title: string; description: string; id: string; page?: boolean }) {
  return <header className="account-heading">
    <div className="account-brand"><span><ChartNoAxesCombined size={19} /></span> Trade Dashboard</div>
    {page ? <h1 id={id}>{title}</h1> : <h3 id={id}>{title}</h3>}
    <p>{description}</p>
  </header>
}

export function AccountCard({ children, label, footer }: { children: ReactNode; label: string; footer?: string }) {
  return <section className="account-card" aria-labelledby={label}>
    {children}
    {footer && <footer className="account-footer"><ShieldCheck size={15} aria-hidden="true" />{footer}</footer>}
  </section>
}
