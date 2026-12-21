// Ember / Fireman — Typst Starter Template for Variable-Data Mail Merge
//
// STATUS: Milestone 1 contract prototype (does NOT replace ReportLab in
// apps/mailmerge/ yet). Demonstrates the JSON -> Typst -> PDF interface for
// USPS Intelligent Mail postcard address sheets.
//
// Usage (when `typst` CLI is installed):
//   typst compile \
//     --root crates/ember-engine/templates \
//     --input data=sample_records.json \
//     crates/ember-engine/templates/address_sheet.typ \
//     /tmp/address_sheet.pdf
//
// Input JSON schema (mirrors apps/mailmerge/models.py):
// {
//   "card_width_pt": 432.0,
//   "card_height_pt": 288.0,
//   "addr_x_in": 2.25,
//   "addr_y_in": 0.5,
//   "font_family": "Liberation Sans",
//   "font_size_pt": 9.5,
//   "records": [
//     {
//       "name": "Jane Doe",
//       "company": "Blackhawk Print Shop",
//       "urbanization": "",
//       "primary_street": "123 Press Way",
//       "sec_primary_street": "Suite 200",
//       "city_state_zip": "MADISON WI 53705-1234",
//       "encodedimbno": "TTFFDAFDADFTADAFDTTDFAAFTDDTTADFFTTFADATDDFADFAFTDDTFDADFTTDDTAAF"
//     }
//   ]
// }

#let data_path = sys.inputs.at("data", default: "sample_records.json")
#let payload = json(data_path)

#let card_w = payload.at("card_width_pt", default: 432.0) * 1pt
#let card_h = payload.at("card_height_pt", default: 288.0) * 1pt
#let addr_x = payload.at("addr_x_in", default: 2.25) * 1in
#let addr_y_from_bottom = payload.at("addr_y_in", default: 0.5) * 1in
#let font_size = payload.at("font_size_pt", default: 9.5) * 1pt
#let records = payload.at("records", default: ())

#set page(
  width: card_w,
  height: card_h,
  margin: 0pt,
)

#set text(
  size: font_size,
  fill: black,
)

#let render_record(rec) = {
  let lines = (
    rec.at("name", default: ""),
    rec.at("company", default: ""),
    rec.at("urbanization", default: ""),
    rec.at("primary_street", default: ""),
    rec.at("sec_primary_street", default: ""),
    rec.at("city_state_zip", default: ""),
  ).filter(line => line != none and line.trim() != "")

  let imb = rec.at("encodedimbno", default: "").trim()

  // Positioned from bottom-left to match apps/mailmerge coordinate convention.
  place(
    bottom + left,
    dx: addr_x,
    dy: -addr_y_from_bottom,
    block(width: 3.5in)[
      #for line in lines [
        #line \
      ]
      #if imb != "" [
        #v(4pt)
        // Production Step 2 will load USPSIMBStandard.ttf from PRINTER_ASSETS_DIR
        // via `--font-path /app/runtime/printer-assets`.
        #text(size: 7pt, tracking: 0.5pt)[#imb]
      ]
    ],
  )
}

#for (idx, rec) in records.enumerate() {
  if idx > 0 {
    pagebreak()
  }
  render_record(rec)
}
