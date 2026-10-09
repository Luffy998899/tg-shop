import "./globals.css";
import type { ReactNode } from "react";

export const metadata = { title: "Nova Keys Admin", description: "Nova Keys store operations" };
export const viewport = { width: "device-width", initialScale: 1, viewportFit: "cover" };
export default function RootLayout({ children }: { children: ReactNode }) {
  return <html lang="en"><body>{children}</body></html>;
}
