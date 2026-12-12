import * as React from "react"
import { cn } from "cn"

function Input({ className, type, ...props }: React.ComponentProps<"input">) {
  return (
    <input
      type={type}
      data-slot="input"
      className={cn(
        "h-9 w-full min-w-0 rounded-lg border border-input bg-card px-3 py-1 text-base transition-[color,border-color,box-shadow] duration-150 outline-none selection:bg-seal/15 selection:text-foreground file:inline-flex file:h-7 file:border-0 file:bg-transparent file:text-sm file:font-medium file:text-foreground placeholder:text-muted-foreground/65 hover:border-foreground/30 disabled:pointer-events-none disabled:cursor-not-allowed disabled:bg-muted/55 disabled:opacity-60 md:text-sm",
        "focus-visible:border-seal/70 focus-visible:ring-[3px] focus-visible:ring-seal/14",
        "aria-invalid:border-destructive aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40",
        className
      )}
      {...props}
    />
  )
}

export { Input }
