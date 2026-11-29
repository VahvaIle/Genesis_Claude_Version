# Pilot report 20261129T103439Z

Started 20261129T103439Z, finished unknown. Cost this run: $0.2279; cumulative: $2.7000.

## Funnel

| stage | count |
|---|---|
| documents collected | 200 |
| documents read | 200 |
| chunks | 658 |
| filtered out (rule) | 0 |
| filtered out (keyword) | 5 |
| filtered out (llm) | 257 |
| signals | 391 |
| projects | 108 |
| shown (act_now/monitor) | 91 |
| hidden: expired | 3 |
| hidden: not_a_project:curriculum | 1 |
| hidden: not_a_project:initiative_only | 1 |
| hidden: not_a_project:land_sale | 6 |
| hidden: not_a_project:policy | 3 |
| hidden: not_a_project:regulation | 1 |
| hidden: not_a_project:zoning_base_map | 1 |
| hidden: tendered | 1 |

## Errors

| kind | count |
|---|---|
| fetch | 0 |
| parse | 4 |
| llm | 10 |
| extract | 10 |
- parse: https://ahjojulkaisu.hel.fi/83602AAD-FE36-CCD8-A40C-A1C02D500000.pdf - missing file: [Errno 2] No such file or directory: 'data/raw/54/5439c9dbc7d08f15366735a19a306f5f83b69db8fe8ab9d228db1be4a94f8dfb.pdf'
- parse: https://ahjojulkaisu.hel.fi/59298602-5133-C240-81DC-A1CE2F800005.pdf - missing file: [Errno 2] No such file or directory: 'data/raw/da/da73735e847ebf8225611e39838354f997ad1262d8a779953769db12a23f5cd0.pdf'
- parse: https://ahjojulkaisu.hel.fi/6BF3C4A4-49E4-C6D0-9535-A1CE2F100000.pdf - missing file: [Errno 2] No such file or directory: 'data/raw/01/01ed13207dc2a538e1a899e845106535ed0615db2af32e26727ca31049734109.pdf'
- parse: https://ahjojulkaisu.hel.fi/6625740F-5556-CCB5-9726-A1BEB0200000.pdf - missing file: [Errno 2] No such file or directory: 'data/raw/da/dab8d22b1d3f0b07e5d9271c0e4ac90ee51afa34bb3877a49f834cd873f09b88.pdf'
- llm: https://ahjojulkaisu.hel.fi/7CC7D6D1-CE9E-CD17-B526-A1E853100001.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/7CC7D6D1-CE9E-CD17-B526-A1E853100001.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/7CC7D6D1-CE9E-CD17-B526-A1E853100001.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/5D1B390B-AC61-C8CB-BCF6-A1E858000003.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/5D1B390B-AC61-C8CB-BCF6-A1E858000003.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/7CC7D6D1-CE9E-CD17-B526-A1E853100001.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/7CC7D6D1-CE9E-CD17-B526-A1E853100001.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/7CC7D6D1-CE9E-CD17-B526-A1E853100001.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/5D1B390B-AC61-C8CB-BCF6-A1E858000003.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/5D1B390B-AC61-C8CB-BCF6-A1E858000003.pdf - attempt 1: model returned invalid JSON twice

## Checks

| check | result | detail |
|---|---|---|
| no window starts before first evidence | PASS | 0 of 434 windows start before first evidence |
| no hidden class is shown | PASS | 0 hidden items shown |
| dates agree across table, next step and sales note | PASS | 0 disagreements in 91 projects |
| every shown service has a supplier profile and a source link | PASS | 0 shown items without a supplier profile or source link |
| all regression tests pass | PASS | 13 tests, 0 failures, 0 errors |
| dashboard generated from this pilot | PASS | output/dashboard.html |
| KPI: precision (shown projects' signals) >= 85% | PASS | 96.7% (n=30) |
| KPI: timing supported by source >= 90% | PASS | 90.0% (n=30) |

## KPIs

| kpi | value | target | n | result |
|---|---|---|---|---|
| precision (shown projects' signals) | 0.9667 | >= 85% | 30 | PASS |
| timing supported by source | 0.9 | >= 90% | 30 | PASS |

## Cost and time per step

| step | seconds | calls | cached | cost_usd | list_cost_usd |
|---|---|---|---|---|---|
| engage | 0.2 | 0 | 0 | 0.0000 | 0.0000 |
| evaluate |  | 30 | 6 | 0.1227 | 0.1504 |
| extract | 196.3 | 396 | 385 | 0.0790 | 1.1656 |
| filter | 1.0 | 653 | 653 | 0.0000 | 0.1344 |
| judge | 26.5 | 0 | 0 | 0.0000 | 0.0000 |
| merge | 159.0 | 518 | 336 | 0.0206 | 0.0600 |
| pipeline_total | 386.7 | 0 | 0 | 0.0000 | 0.0000 |
| read | 0.9 | 0 | 0 | 0.0000 | 0.0000 |
| relevance | 0.1 | 0 | 0 | 0.0000 | 0.0000 |
| sales_note | 28.9 | 91 | 72 | 0.0056 | 0.0276 |
| score | 0.1 | 0 | 0 | 0.0000 | 0.0000 |

## Diff vs previous pilot

Added 8, removed 7, reclassified 9.
- added: hilatien pavilion replacement building hilatien paviljongin korvaava
- added: karhukallio daycare and early education facilities new building karhukallion päiväkoti ja alkuopetustilat uudisrakennus
- added: lapinlahti hospital renovation lapinlahden sairaala lapinlahden sairaalan perusparannus
- added: malmitalo renovation malmitalo perusparannus
- added: päiväkoti aleksi renovation daghemmet alexia
- added: replacement and expansion of yjt surveillance camera system
- added: sarvikuono block pharmacy and fennia house renovation sarvikuono kortteli k 31 apteekintalo ja fennia talo perusparannus
- added: vironniemi office building renovation vironkatu 2
- removed: malminkartano heart apollon school primary and pre primary education malminkartanon sydän apollon koulu ala aste es
- removed: maunula primary school renovation and extension maunulan ala asteen koulu månsas lågstadieskola
- removed: medialukio extension and pikku finlandia conversion to high school use helsingin medialukio medialukion lisätila ja pikku finlandian muutos lukiokäyttöön
- removed: paloheinä outdoor lodge renovation paloheinän ulkoilumaja po perusparannus
- removed: renovation of daghemmet lasse maja daycare
- removed: suursuon virastotalo renovation suursuonlaita 1
- removed: western trams länsiratikat
- reclassified: hakaniemenranta plot 11209 1 development: monitor -> hidden
- reclassified: katajanokka customs and warehouse building development katajanokan tulli ja pakkahuone: monitor -> hidden
- reclassified: laajasalo kruunuvuorenranta residential block laajasalon kruunuvuorenranta tontti 49333 1: act_now -> hidden
- reclassified: maintenance responsibility transfer and expansion for mäkelänkatu extension and itäväylä: monitor -> act_now
- reclassified: mellunkylä district infrastructure works: act_now -> monitor
- reclassified: new and extension building projects for culture and leisure sector kulttuuri ja vapaa aikatoimialan uudis ja lisärakennushankkeet: act_now -> monitor
- reclassified: new and extension building projects for education and training sector kasvatus ja koulutustoimialan uudis ja lisärakennushankkeet: act_now -> monitor
- reclassified: sale of residential apartment block plots nihti sörnäinen tontit 10672 3 and 10672 4: monitor -> hidden
- reclassified: urban construction and renovation guidelines update rakennusjärjestyksen uusiminen: monitor -> hidden

## Example projects

| name | class | score | best window | next step | budget EUR | source |
|---|---|---|---|---|---|---|
| Kontulankuja infill residential construction and parking facility (Mellunkylän Kontulankujan asemakaavan muutos nro 12981) | monitor | 70 | main_contract 2027-08-19..2028-03-19 | Contact Anna Villeneuve, kaupunginsihteeri from 2027-08 about Main contract (estimated tender 2028-05). | 300000.0 | https://paatokset.hel.fi/fi/asia/hel-2024-009445/e820c56b-6bcd-c602-9ddd-a1e476d00004 |
| Heavy maintenance of M300 metro trains (M300-metrojunien raskashuolto) | act_now | 68 | building_services 2026-09-16..2027-08-05 | Contact Timo Lindén now about Building services (HVAC, electrical, plumbing): the contact window closes 2027-08, before the estimated tender 2027-10. | 11533000.0 | https://paatokset.hel.fi/fi/asia/hel-2024-003560/249c9c97-1c77-40b0-a1c6-dc0c0103e385 |
| Mellunmäki Centre zoning amendment (Mellunmäen keskuksen asemakaavan muutos) | act_now | 68 | project_management 2026-01-18..2027-05-20 | Contact kaupunginsihteeri Anna Villeneuve now about Project and construction management: the contact window closes 2027-05, before the estimated tender 2027-07. | 25600000.0 | https://paatokset.hel.fi/fi/asia/hel-2019-001658/17bae8a5-33e1-c224-b82f-a1e476c00003 |
| Suutarila, Siltamäki Centre zoning amendment (nro 13019) | monitor | 68 | main_contract 2027-12-01..2028-09-30 | Contact Lassi Mustonen, Arkkitehti, asemakaavoitus from 2027-12 about Main contract (estimated tender 2028-11). | 1180000.0 | https://paatokset.hel.fi/fi/asia/hel-2023-000412/098b7d9e-9fee-45bd-bf65-246bd2e2cae0 |
| Töölönlahdenpuisto Park Plan (Töölönlahdenpuisto, puistosuunnitelma) | act_now | 68 | building_services 2026-11-29..2027-05-01 | Contact Kaupunkiympäristön toimiala now (urgent) about Building services (HVAC, electrical, plumbing): the contact window closes 2027-05, before the estimated tender 2027. | 12800000.0 | https://paatokset.hel.fi/fi/asia/hel-2025-005545/0d0d1a7e-c830-4898-b02d-5ee43a19a28e |
