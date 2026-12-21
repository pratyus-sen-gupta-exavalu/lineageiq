import { useState } from "react";
import { Network, Search, Table2 } from "lucide-react";
import type { Job, SessionsDoc } from "@/lib/api";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import SavedLineagePage from "@/pages/SavedLineagePage";
import SearchLineagePage from "@/pages/SearchLineagePage";

/** Lineage explorer: Saved lineage, and Search by object (table, column, report ...). The search bar on the
 *  right searches objects by name: typing in it opens Search by object. */
export default function LineageExplorerPage({ sub, setSub, doc, version, job, onStarted, onChange, goto, openId, onOpened }: {
  sub: string; setSub: (s: string) => void; doc: SessionsDoc | null; version: number; job: Job | undefined;
  onStarted: (j: Job) => void; onChange: () => void | Promise<void>; goto: (tab: string) => void; openId: string | null; onOpened: () => void;
}) {
  const [q, setQ] = useState("");
  return (
    <Tabs value={sub} onValueChange={setSub}>
      <div className="flex flex-wrap items-center gap-3">
        <TabsList>
          <TabsTrigger value="saved"><Network />Saved lineage</TabsTrigger>
          <TabsTrigger value="search"><Table2 />Search by object</TabsTrigger>
        </TabsList>
        <div className="relative ml-auto w-72">
          <Search className="absolute left-2.5 top-2 h-4 w-4 text-muted-foreground" />
          <Input value={q} onChange={(e) => { setQ(e.target.value); if (e.target.value) setSub("search"); }} placeholder="Search tables, columns, reports…" className="h-8 pl-8" />
        </div>
      </div>
      <TabsContent value="saved" className="rounded-none border-0 bg-transparent p-0 shadow-none md:p-0"><SavedLineagePage doc={doc} version={version} job={job} onStarted={onStarted} onChange={onChange} goto={goto} openId={openId} onOpened={onOpened} /></TabsContent>
      <TabsContent value="search" className="rounded-none border-0 bg-transparent p-0 shadow-none md:p-0"><SearchLineagePage doc={doc} version={version} q={q} setQ={setQ} /></TabsContent>
    </Tabs>
  );
}
