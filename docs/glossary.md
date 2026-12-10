# Glossary

## Insurance and fleet terms
| Term | Meaning in this project |
|---|---|
| **Underwriting (UW)** | Deciding whether to insure a risk, on what terms and at what price |
| **Submission** | A broker's request for a quote: applications, schedules and loss runs |
| **Broker** | An intermediary who brings business on the insured's behalf |
| **Insured / Named insured** | The fleet operator being insured (e.g. Ridgeline Freight LLC) |
| **Commercial auto / Fleet** | Insurance for business vehicles. The fleet is the vehicles one insured operates |
| **Power unit (PU)** | A self-propelled vehicle (tractor or truck). Trailers are not PUs. Fleet size = number of PUs |
| **ACORD** | The insurance-industry standards body. Its forms are the standard way brokers submit applications |
| **ACORD 125** | Commercial Insurance Application: applicant, producer, lines of business, prior carriers, loss history summary |
| **ACORD 127** | Business Auto Section: driver information and some vehicle and coverage details |
| **ACORD 129** | Vehicle Schedule: VIN, year, make, model, GVW, garaging, cost new and coverages per vehicle. Multiple pages when the fleet exceeds one page's slots |
| **ACORD 163** | Commercial Auto Driver Information Schedule: a driver list beyond what the 127 holds |
| **Form edition** | The version date printed on an ACORD form, e.g. `ACORD 125 (2016/03)`. Field layouts differ between editions, so there is one field map per edition |
| **AcroForm / fillable PDF** | A PDF with named form fields. Values are read directly, with no OCR or LLM |
| **Flattened / scanned PDF** | A filled form printed to PDF (text, no fields) or scanned to images. Needs the LLM to extract |
| **Loss run** | A prior carrier's claim history report. Intake recognises and skips it |
| **CDL / Endorsements / Restrictions** | Commercial driver's licence / added privileges (hazmat, passenger, tanker) / limits (corrective lenses, no air brakes) |
| **USDOT / MC number** | Federal carrier ID / interstate for-hire operating authority |
| **VIN** | Vehicle Identification Number. Its 9th character is a check digit; a wrong one raises `DQ_INVALID_VIN` |
| **GVWR / Vehicle class** | Gross Vehicle Weight Rating. Classes run 1–8; class 8 is a heavy tractor. A CDL is required above 26,000 lb |
| **Radius of operation** | Local (<50 mi), intermediate (50–200 mi), long haul (>200 mi) |
| **Garaging** | Where vehicles are kept |
| **Commodity / Hazmat** | What is hauled / hazardous materials |

## Technical terms
| Term | Meaning |
|---|---|
| **Package / manifest** | The files of one submission under `submissions-inbox/{SID}/`. `manifest.json` lists them; its PUT starts intake |
| **Run id** | The first 12 hex characters of the manifest's sha256. Names the run's artifacts, so a repeated event rewrites the same objects |
| **Extraction path** | How a document was read: `acroform`, `vision_llm`, or `xlsx` for the driver schedule (`text_llm` appears only in reports written before 2026-12-09) |
| **Provenance** | Per-field record of the document, path and confidence a value came from |
| **DQ flag** | A data-quality flag in the report, e.g. `DQ_VEHICLE_COUNT_MISMATCH` |
| **Model tier** | A named LLM task in `config/models/<env>.yaml` (`classify`, `extract_vision`) |
| **Port / Adapter** | The interface the code depends on / a pluggable implementation, chosen per adapter profile (`test`, `local`) in `fleetuw.config.wiring` |
| **OTel span / trace** | A timed unit of work / the span tree of one intake run |
| **Compose profile** | A named group of Docker Compose services (`infra`, `observability`, `app`, `tools`) |
