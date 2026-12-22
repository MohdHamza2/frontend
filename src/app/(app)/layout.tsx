"use client";
import { Shell } from "@/components/Shell";
import { AppProvider } from "@/lib/app";

export default function AppLayout({ children }: { children: React.ReactNode }) {
  return <AppProvider><Shell>{children}</Shell></AppProvider>;
}
