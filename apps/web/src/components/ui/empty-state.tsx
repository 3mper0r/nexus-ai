import type { ReactNode } from "react";

import { cardClasses } from "./styles";

/** What to show when there is nothing yet, with the next step. */
export function EmptyState({
  title,
  description,
  action,
  icon,
}: {
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  icon?: ReactNode;
}) {
  return (
    <div className={`${cardClasses} flex flex-col items-center gap-3 px-6 py-10 text-center`}>
      {icon && <div className="text-muted">{icon}</div>}
      <p className="font-medium text-foreground">{title}</p>
      {description && <p className="max-w-md text-sm text-muted">{description}</p>}
      {action && <div className="pt-1">{action}</div>}
    </div>
  );
}
