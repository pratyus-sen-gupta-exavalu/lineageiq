import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { NodeOption } from "@/lib/api";
import { useColors } from "@/lib/config";

export function NodePicker({ options, value, onChange, placeholder = "Pick a starting point" }:
  { options: NodeOption[]; value: string; onChange: (v: string) => void; placeholder?: string }) {
  const { systemNames } = useColors();
  const groups = systemNames.map((s) => [s, options.filter((o) => o.system === s)] as const).filter(([, o]) => o.length);
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger><SelectValue placeholder={placeholder} /></SelectTrigger>
      <SelectContent>
        {groups.map(([s, opts]) => (
          <SelectGroup key={s}><SelectLabel>{s}</SelectLabel>
            {opts.map((o) => <SelectItem key={o.id} value={o.id}>{o.label}</SelectItem>)}
          </SelectGroup>
        ))}
      </SelectContent>
    </Select>
  );
}
