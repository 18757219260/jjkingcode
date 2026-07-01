---
name: agri-structure-note
description: Use when the user provides colloquial agricultural descriptions about wheat or rice crops, including fertilizers, irrigation, yields, costs, growth stages, or field blocks. Also triggered by spoken farming operation records that need to be structured into CropRecord format for validation and storage.
---

# Agri Structure Note

Convert colloquial farming descriptions into structured CropRecord data via AI dialogue, validated against Pydantic schema, saved as JSON.

## Core Flow

### Step 0 - Load Field Directory
Scan skill_inputs/*.geojson. Parse each feature: name, area_mu, center_lon, center_lat. Build FieldBlock list for fuzzy match. No GeoJSON? Tell user to draw fields in GIS first, export to skill_inputs/.

### Step 1 - Semantic Extraction
Parse farmer speech:
- Field matching: fuzzy-match name against Step 0 directory, auto-fill FieldBlock
- Crop ID: wheat or rice, create CropRecord
- Dialect normalize: dadibottom, er'an-DAP, feifang-drone
- Protect terms: spray/drug/pesticide/catch insects -> map to ProtectionRecord (target, chemical_name, amount_per_mu, method, growth_stage)
- Non-standard units: ask conversion for bucket/bag/cart - NEVER GUESS
- Missing fields: list ALL in next_question at once, not one-by-one

### Step 2 - Pydantic Validation
Run via schema.py. On failure, aggregate ALL errors - never report just the first one.
Key rules (in schema.py, AI just runs it): urea 5-50 jin/mu, compound 10-100, DAP 10-60; wheat yield 400-1200, rice 800-1500; wheat no seedling/transplant, rice no greening; date chain with minimum gaps; winter wheat Oct-Nov planting auto-corrects later stages to next year.

### Step 3 - Output LLMResponse
Return LLMResponse with ui_type=agri_interactive_form_card. validation_errors map to flat JSON paths (e.g. wheat.base_seedlings_wan_per_mu). next_question stays conversational, asking 2-3 core missing items at once.

### Step 4 - Save
Write to skill_outputs/{farmer}_{crop}_{date}.json with geojson_ref.

## Field Mapping

| Say | Property | Type |
|-----|----------|------|
| area | area_mu | float |
| variety | variety | str |
| planting date | planting_date | date |
| seeding rate | seeding_rate_jin_per_mu | float |
| base seedlings | base_seedlings_wan_per_mu | float |
| base fertilizer | base_fertilizer_amount_jin_per_mu | float |
| yield | yield_jin_per_mu | float |
| moisture | moisture_content | float |
| harvest date | harvest_date | date |
| tillering/seedling stage | tillering_stage | date |
| jointing/transplant stage | jointing_stage | date |
| flowering stage | flowering_stage | date |
| filling stage | filling_stage | date |
| maturity stage | maturity_stage | date |
| cost items | *_cost_per_mu | float |
| rent/selling price | land_rent/selling_price | float |
| topdressing #N | topdressings[N-1] | record |
| irrigation #N | irrigations[N-1] | record |
| protection #N | protections[N-1] | record |

## Defaults
- NEVER auto-fill defaults - they are placeholder suggestions only
- Write defaults only after farmer confirms
- Only seeding_rate, base_seedlings, moisture have defaults (see schema.py)
- Growth dates and costs NEVER have defaults

## I/O
skill_inputs/ to GeoJSON fields
skill_outputs/ to structured JSON with geojson_ref

## Common Mistakes

| Wrong | Right |
|-------|-------|
| Ask one field at a time | List ALL missing fields at once |
| Report first error only | Aggregate ALL via ValidationError |
| Skip GeoJSON, parse speech raw | Always run Step 0 first |
| Accept non-standard units silently | Ask for conversion rule |
| Accept dialect as-is | Normalize farmer slang |
| Accept protect terms as-is | Map spray/drug to ProtectionRecord fields |
| Save without geojson_ref | Always include for traceability |
| Auto-fill defaults | Only fill after confirmation |
| Recite all data after validation | Short colloquial confirmation |
