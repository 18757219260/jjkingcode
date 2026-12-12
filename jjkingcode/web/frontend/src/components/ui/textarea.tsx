import * as React from "react"
import { cn } from "cn"

function Textarea({ className, ...props }: React.ComponentProps<"textarea">) {
  return (
    <textarea
      data-slot="textarea"
      className={cn(
        "flex field-sizing-content min-h-16 w-full rounded-lg border border-input bg-card px-3 py-2 text-base leading-relaxed transition-[color,border-color,box-shadow] duration-150 outline-none placeholder:text-muted-foreground/65 hover:border-foreground/30 focus-visible:border-seal/70 focus-visible:ring-[3px] focus-visible:ring-seal/14 disabled:cursor-not-allowed disabled:bg-muted/55 disabled:opacity-60 aria-invalid:border-destructive aria-invalid:ring-destructive/20 md:text-sm dark:aria-invalid:ring-destructive/40",
        className
      )}
      {...props}
    />
  )
}

export { Textarea }
