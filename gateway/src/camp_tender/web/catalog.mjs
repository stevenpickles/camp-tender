/* What each reading is called, how it is written, and which sources may provide it (ADR-7).
   The gateway decides what exists. A record that is not listed here is still shown, by its ID. */

const field = (id, label, kind, owners, unit = '', digits = 0, words = null) =>
  ({ id, label, kind, owners, unit, digits, words });

const COACH = ['ids_can', 'ble'];
const ON_OFF = ['on', 'off'];

/* The names in the owner's OneControl app. A light and an awning can share one, so each light's
   label ends in "light". */
const LIGHTS = [
  ['front_awning', 'Front awning'],
  ['front_cap', 'Front cap'],
  ['galley', 'Galley'],
  ['garage_awning', 'Garage awning'],
  ['garage_ceiling', 'Garage ceiling'],
  ['kitchen_accent', 'Kitchen accent'],
  ['kitchen_ceiling', 'Kitchen ceiling'],
  ['kitchen_pendants', 'Kitchen pendants'],
  ['kitchen_under_cabinet', 'Kitchen under cabinet'],
  ['living_room_ceiling', 'Living room ceiling'],
  ['loft', 'Loft'],
  ['ods_flood', 'ODS flood'],
  ['patio_awning', 'Patio awning'],
  ['slide_awning', 'Slide awning'],
  ['slide_ceiling', 'Slide ceiling'],
  ['soffit', 'Soffit'],
  ['underbody_accent', 'Underbody accent'],
];
export const ZONES = [['bedroom', 'Bedroom'], ['garage', 'Garage'], ['main', 'Main']];
/* What these say is whether the motor moves. Nothing knows whether a slide is in or out. */
export const MOTORS = [
  ['slide_1', 'Slide 1'], ['slide_2', 'Slide 2'], ['slide_3', 'Slide 3'],
  ['front_awning', 'Front awning'], ['garage_awning', 'Garage awning'],
  ['patio_awning', 'Patio awning'], ['slide_awning', 'Slide awning'],
];

export const FIELDS = new Map([
  ...[1, 2].flatMap((n) => [
    field(`shore.l${n}.voltage`, `Shore L${n} voltage`, 'number', ['watchdog'], 'V', 1),
    field(`shore.l${n}.current`, `Shore L${n} current`, 'number', ['watchdog'], 'A', 1),
    field(`shore.l${n}.power`, `Shore L${n} power`, 'number', ['watchdog'], 'W'),
  ]),
  field('shore.energy', 'Shore energy', 'number', ['watchdog'], 'kWh', 1),
  field('gx.battery.soc', 'Battery charge', 'number', ['gx'], '%'),
  field('gx.battery.voltage', 'Battery voltage', 'number', ['gx'], 'V', 2),
  field('gx.battery.current', 'Battery current', 'number', ['gx'], 'A', 1),
  field('gx.battery.power', 'Battery power', 'number', ['gx'], 'W'),
  field('onecontrol.battery.voltage', 'OneControl battery voltage', 'number', ['ble'], 'V', 2),
  field('solar.power', 'Solar power', 'number', ['mppt', 'gx'], 'W'),
  field('solar.current', 'Solar current', 'number', ['mppt', 'gx'], 'A', 1),
  field('gx.ac_out.l1.power', 'Inverter output L1', 'number', ['gx'], 'W'),
  field('gx.ac_out.l2.power', 'Inverter output L2', 'number', ['gx'], 'W'),
  field('tank.fresh', 'Fresh tank', 'number', COACH, '%'),
  field('tank.grey_1', 'Grey tank 1', 'number', COACH, '%'),
  field('tank.grey_2', 'Grey tank 2', 'number', COACH, '%'),
  field('tank.black', 'Black tank', 'number', COACH, '%'),
  field('tank.fuel', 'Fuel tank', 'number', COACH, '%'),
  field('water.pump', 'Water pump', 'flag', COACH, '', 0, ON_OFF),
  field('water.fresh_tank_heater', 'Fresh tank heater', 'flag', COACH, '', 0, ON_OFF),
  field('water.holding_tanks_heater', 'Holding tanks heater', 'flag', COACH, '', 0, ON_OFF),
  ...LIGHTS.map(([id, label]) => field(`light.${id}`, `${label} light`, 'flag', COACH, '', 0, ON_OFF)),
  ...ZONES.flatMap(([id, label]) => [
    field(`climate.${id}.temperature`, `${label} temperature`, 'number', COACH, '\u00b0F'),
    field(`climate.${id}.action`, `${label} climate`, 'word', COACH),
  ]),
  field('onecontrol.generator.state', 'Generator', 'word', ['ble']),
  ...MOTORS.map(([id, label]) => field(`motion.${id}`, label, 'word', COACH)),
  field('position.leveling', 'Leveling', 'word', COACH),
].map((entry) => [entry.id, entry]));

export const WASTE = ['tank.grey_1', 'tank.grey_2', 'tank.black'];
export const TANKS = ['tank.fresh', ...WASTE, 'tank.fuel'];
export const SHORE_LEGS = ['shore.l1.power', 'shore.l2.power'];
export const OUTPUT_LEGS = ['gx.ac_out.l1.power', 'gx.ac_out.l2.power'];

/* A missing one of these is an exception even if nothing has ever mentioned it. A coach that
   does not have it says so in NOT_FITTED, and then there is no record. Add the first part of
   any new kind of reading here if its absence matters. For the rest, a value that was never seen reads as "not
   available yet": on the real coach most of them have no read-only source (ADR-6). */
const EXPECTED = /^(tank|shore|gx|solar)\./;
export const isExpected = (id) => EXPECTED.test(id);

export const SOURCES = new Map([
  ['ids_can', 'Coach bus'],
  ['ble', 'OneControl'],
  ['watchdog', 'Power monitor'],
  ['gx', 'Victron GX'],
  ['mppt', 'Solar controller'],
  ['shunt', 'Battery shunt'],
  ['bms', 'Battery BMS'],
  ['inverter', 'Inverter'],
  ['generator_status', 'Generator status'],
  ['restored', 'Remembered'],
]);
export const sourceName = (id) => SOURCES.get(id) ?? id;

export function describe(id) {
  const known = FIELDS.get(id);
  if (known) return known;
  const words = id.startsWith('light.') ? ON_OFF : null;
  return field(id, id, 'any', [], '', 1, words);
}
