import type { ReactNode } from "react";
import type { Label } from "./describe";

/** The shape repeats the tone: circle, triangle, octagon or ring. */
export const StatusMark = ({ text, tone }: Label) => (
  <span className="status"><i className={`mark mark-${tone}`} aria-hidden="true" />{text}</span>
);

export const Panel = ({ title, children, className = "" }: { title: string; children: ReactNode; className?: string }) => (
  <section className={`panel ${className}`}><h2>{title}</h2>{children}</section>
);

export const Empty = ({ title, children }: { title: string; children?: ReactNode }) => (
  <div className="empty"><h2>{title}</h2>{children}</div>
);

/** Wide tables scroll inside their panel instead of stretching the page. */
export const Table = ({ label, head, children }: { label: string; head: string[]; children: ReactNode }) => (
  <div className="table" tabIndex={0} role="region" aria-label={label}>
    <table>
      <thead><tr>{head.map(name => <th key={name} scope="col">{name}</th>)}</tr></thead>
      <tbody>{children}</tbody>
    </table>
  </div>
);
