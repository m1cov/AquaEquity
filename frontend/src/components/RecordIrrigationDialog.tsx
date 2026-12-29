import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { z } from "zod";
import { Droplets } from "lucide-react";
import { api } from "@/lib/api";
import { formatLiters, localDateString } from "@/lib/irrigation";
import { IRRIGATION_QUERY_KEY } from "@/hooks/useIrrigation";
import { toast } from "@/hooks/use-toast";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";

const schema = z.object({
  date: z.string().regex(/^\d{4}-\d{2}-\d{2}$/, "Pick a date"),
  amount_liters: z.coerce.number().positive("Enter liters above 0").max(100_000_000),
  note: z.string().trim().max(500).optional(),
});

/** Button + dialog to record water that was really applied to a farm. */
export function RecordIrrigationDialog({ farmId, farmName }: { farmId: string; farmName: string }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const today = localDateString();

  async function onSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const parsed = schema.safeParse(Object.fromEntries(new FormData(e.currentTarget).entries()));
    if (!parsed.success) {
      const errs: Record<string, string> = {};
      parsed.error.issues.forEach((i) => { errs[i.path[0] as string] = i.message; });
      setErrors(errs);
      return;
    }
    setErrors({});
    setBusy(true);
    try {
      const saved = await api.recordIrrigation({
        farm_id: farmId,
        date: parsed.data.date,
        amount_liters: parsed.data.amount_liters,
        note: parsed.data.note || undefined,
      });
      toast(
        saved.over_quota
          ? {
              title: "Irrigation recorded — over quota",
              description: `${formatLiters(saved.used_on_date_liters)} used on ${saved.date}, quota is ${formatLiters(saved.quota_liters)}.`,
              variant: "destructive",
            }
          : {
              title: "Irrigation recorded",
              description: `${formatLiters(saved.amount_liters)} (${saved.amount_mm} mm) on ${saved.date}.`,
            },
      );
      setOpen(false);
      qc.invalidateQueries({ queryKey: IRRIGATION_QUERY_KEY });
    } catch (err: unknown) {
      const message = err instanceof Error && err.message ? err.message : "Unknown error";
      toast({ title: "Could not record irrigation", description: message, variant: "destructive" });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(o) => { setOpen(o); if (!o) setErrors({}); }}>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm">
          <Droplets className="h-4 w-4" /> Record irrigation
        </Button>
      </DialogTrigger>
      <DialogContent className="max-w-sm">
        <DialogHeader>
          <DialogTitle>Record irrigation</DialogTitle>
          <DialogDescription>
            Water you really applied to {farmName}. The soil-water estimate uses this, not the recommendation.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={onSubmit} className="grid gap-4">
          <div className="grid gap-1.5">
            <Label htmlFor="irr-date">Date</Label>
            <Input id="irr-date" name="date" type="date" defaultValue={today} max={today} />
            {errors.date && <p className="text-xs text-destructive">{errors.date}</p>}
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="irr-liters">Water applied (liters)</Label>
            <Input id="irr-liters" name="amount_liters" type="number" min="1" step="any" placeholder="e.g. 20000" />
            {errors.amount_liters && <p className="text-xs text-destructive">{errors.amount_liters}</p>}
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="irr-note">Note (optional)</Label>
            <Input id="irr-note" name="note" maxLength={500} placeholder="e.g. drip line A" />
          </div>
          <Button type="submit" disabled={busy}>{busy ? "Saving…" : "Save"}</Button>
        </form>
      </DialogContent>
    </Dialog>
  );
}
