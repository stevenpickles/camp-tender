/* What each reading is called, how it is written, and which sources may provide it (ADR-7).
   The gateway decides what exists. A record that is not listed here is still shown, by its ID. */

const field = (id, label, kind, owners, unit = '', digits = 0, words = null) =>
  ({ id, label, kind, owners, unit, digits, words });

const COACH = ['ids_can', 'ble'];
const ON_OFF = ['on', 'off'];
const RUNNING = ['running', 'off'];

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
  field('water.pump', 'Water pump', 'flag', COACH, '', 0, ON_OFF),
  field('water.heater', 'Water heater', 'flag', COACH, '', 0, ON_OFF),
  field('light.interior', 'Interior lights', 'flag', COACH, '', 0, ON_OFF),
  field('light.awning', 'Awning light', 'flag', COACH, '', 0, ON_OFF),
  field('climate.air_conditioner', 'Air conditioner', 'flag', COACH, '', 0, RUNNING),
  field('climate.furnace', 'Furnace', 'flag', COACH, '', 0, RUNNING),
  field('onecontrol.generator.state', 'Generator', 'word', ['ble']),
  field('position.slide', 'Slide', 'word', COACH),
  field('position.awning', 'Awning', 'word', COACH),
  field('position.leveling', 'Leveling', 'word', COACH),
].map((entry) => [entry.id, entry]));

export const WASTE = ['tank.grey_1', 'tank.grey_2', 'tank.black'];
export const TANKS = ['tank.fresh', ...WASTE];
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
