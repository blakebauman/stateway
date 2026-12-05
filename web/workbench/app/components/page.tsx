import { Alert, AlertDescription, AlertTitle } from '@stateway/ui/alert';
import type { ReactNode } from 'react';

/** A page's title row, with its actions at the end. */
export function PageHeader(props: { title: string; description: string; children?: ReactNode }) {
  return (
    <header className="flex flex-wrap items-end gap-3 pb-4">
      <div className="mr-auto">
        <h1 className="font-semibold text-lg">{props.title}</h1>
        <p className="text-muted-foreground text-sm">{props.description}</p>
      </div>
      {props.children}
    </header>
  );
}

/** Why the page has nothing to show. */
export function Unavailable({ message }: { message: string }) {
  return (
    <Alert variant="destructive">
      <AlertTitle>This page could not load</AlertTitle>
      <AlertDescription>{message}</AlertDescription>
    </Alert>
  );
}

export function when(timestamp: string): string {
  const date = new Date(timestamp);
  return Number.isNaN(date.getTime()) ? timestamp : date.toLocaleString();
}
