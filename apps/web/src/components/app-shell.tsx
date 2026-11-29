import Link from "next/link";
import { type ComponentType, type ReactNode, Suspense } from "react";

import { logoutAction } from "@/app/(auth)/actions";
import { NexusMark } from "@/components/brand";
import { Disclosure } from "@/components/disclosure";
import { NavLink } from "@/components/nav-link";

/**
 * The signed-in workspace (M5): one header with the primary navigation and an account
 * menu, one main region, one footer. On narrow screens the navigation collapses into a
 * disclosure menu (a real button with aria-expanded; Escape closes it).
 */
export function AppShell({
  email,
  csrf,
  children,
}: {
  email: string;
  csrf: string;
  children: ReactNode;
}) {
  return (
    <div className="flex min-h-dvh flex-col">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-4 focus:z-50 focus:rounded-md focus:bg-accent focus:px-3 focus:py-2 focus:text-on-accent"
      >
        Skip to content
      </a>
      <header className="sticky top-0 z-20 border-b border-border bg-canvas/90 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-6xl items-center justify-between gap-3 px-4 sm:px-6">
          <div className="flex min-w-0 items-center gap-6">
            <Link href="/" className="flex shrink-0 items-center gap-2.5" aria-label="NEXUS AI overview">
              <NexusMark />
              <span className="font-mono text-sm font-semibold tracking-[0.2em] text-foreground">
                NEXUS<span className="text-accent">·AI</span>
              </span>
            </Link>
            <nav aria-label="Primary" className="hidden items-center gap-1 text-sm md:flex">
              <Suspense fallback={<NavItems Item={PlainLink} />}>
                <NavItems Item={NavLink} />
              </Suspense>
            </nav>
          </div>
          <div className="flex items-center gap-2">
            <AccountMenu email={email} csrf={csrf} />
            <MobileMenu />
          </div>
        </div>
      </header>
      <main id="main" tabIndex={-1} className="mx-auto w-full max-w-6xl flex-1 px-4 py-8 outline-none sm:px-6 sm:py-12">
        {children}
      </main>
      <footer className="border-t border-border">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-2 px-4 py-4 text-xs text-muted sm:px-6">
          <span>NEXUS AI · answers cite your documents, page by page</span>
          <Link href="/status" className="rounded px-1 hover:text-foreground">
            System status
          </Link>
        </div>
      </footer>
    </div>
  );
}

const NAV_ITEMS = [
  ["/", "Overview"],
  ["/documents", "Documents"],
  ["/search", "Search"],
  ["/chat", "Chat"],
] as const;

type ItemProps = { href: string; children: ReactNode };

function NavItems({ Item }: { Item: ComponentType<ItemProps> }) {
  return (
    <>
      {NAV_ITEMS.map(([href, label]) => (
        <Item key={href} href={href}>
          {label}
        </Item>
      ))}
    </>
  );
}

function PlainLink({ href, children }: ItemProps) {
  return (
    <Link
      href={href}
      className="whitespace-nowrap rounded-md px-3 py-1.5 text-muted transition-colors hover:bg-surface-raised hover:text-foreground"
    >
      {children}
    </Link>
  );
}

const menuPanel =
  "absolute right-0 z-30 mt-2 w-60 rounded-card border border-border bg-surface-raised p-1.5 shadow-xl shadow-black/40";
const menuItem =
  "block w-full rounded-md px-3 py-2 text-left text-sm text-foreground hover:bg-surface focus-visible:bg-surface";

function AccountMenu({ email, csrf }: { email: string; csrf: string }) {
  // The accessible name starts with the visible text (WCAG 2.5.3 Label in Name): the
  // email is the visible label on wide screens and a screen-reader-only one elsewhere.
  return (
    <Disclosure
      label={`${email}: account menu`}
      buttonClassName="flex items-center gap-2 rounded-md px-2 py-1.5 text-sm text-muted hover:bg-surface-raised hover:text-foreground"
      panelClassName={menuPanel}
      button={
        <>
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden="true" className="text-accent">
            <circle cx="12" cy="8" r="3.5" stroke="currentColor" strokeWidth="1.5" />
            <path d="M5 20c1.2-3.6 3.8-5.5 7-5.5s5.8 1.9 7 5.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
          </svg>
          <span className="sr-only max-w-40 truncate lg:not-sr-only">{email}</span>
        </>
      }
    >
      <p className="truncate px-3 py-2 text-xs text-muted" title={email}>
        Signed in as <span className="text-foreground">{email}</span>
      </p>
      <Link href="/account" className={menuItem}>
        Account and sessions
      </Link>
      <Link href="/status" className={menuItem}>
        System status
      </Link>
      <form action={logoutAction}>
        <input type="hidden" name="csrf" value={csrf} />
        <button type="submit" className={`${menuItem} text-danger`}>
          Sign out
        </button>
      </form>
    </Disclosure>
  );
}

function MobileMenu() {
  return (
    <div className="md:hidden">
      <Disclosure
        label="Main menu"
        buttonClassName="flex items-center rounded-md p-2 text-muted hover:bg-surface-raised hover:text-foreground"
        panelClassName={menuPanel}
        button={
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path d="M4 7h16M4 12h16M4 17h16" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
          </svg>
        }
      >
        <nav aria-label="Primary (menu)">
          {NAV_ITEMS.map(([href, label]) => (
            <Link key={href} href={href} className={menuItem}>
              {label}
            </Link>
          ))}
        </nav>
      </Disclosure>
    </div>
  );
}
