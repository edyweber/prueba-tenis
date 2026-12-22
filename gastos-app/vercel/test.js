import test from 'node:test';
import assert from 'node:assert';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
process.env.LOCAL_DATA_FILE = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'gastos-')), 'd.json');
const { ejecutar } = await import('./lib/app.js');
const P = 'gastos2026';

test('pide contraseña', async () => {
  await assert.rejects(ejecutar({ pass: 'x', fn: 'getData' }), /Contraseña/);
});
test('arranca con los datos de la planilla', async () => {
  const d = await ejecutar({ pass: P, fn: 'getData' });
  assert.strictEqual(d.movimientos.length, 54);
  assert.deepStrictEqual(d.config, { dolar: 1550, socios: ['GCM', 'EW', 'LM', 'JG'] });
  const ew = d.movimientos.filter(m => m.persona === 'EW' && m.tipo === 'Gasto');
  assert.strictEqual(Math.round(ew.reduce((a, m) => a + m.monto, 0) * 100) / 100, 1015.32);
});
test('carga, borra, configura y liquida (y persiste)', async () => {
  let d = await ejecutar({ pass: P, fn: 'addMovimiento', args: [{ fecha: '2026-11-05', tipo: 'Gasto', descripcion: 'Test', moneda: 'USD', monto: '10', persona: 'EW' }] });
  const nuevo = d.movimientos.find(m => m.descripcion === 'Test');
  assert.ok(nuevo && nuevo.monto === 10);
  d = await ejecutar({ pass: P, fn: 'getData' });
  assert.strictEqual(d.movimientos.length, 55);
  d = await ejecutar({ pass: P, fn: 'deleteMovimiento', args: [nuevo.id] });
  assert.strictEqual(d.movimientos.length, 54);
  d = await ejecutar({ pass: P, fn: 'saveConfig', args: [{ dolar: 1600, socios: ['GCM', ' EW', ''] }] });
  assert.deepStrictEqual(d.config, { dolar: 1600, socios: ['GCM', 'EW'] });
  d = await ejecutar({ pass: P, fn: 'liquidarTodo' });
  assert.ok(d.movimientos.every(m => m.liquidado));
});
test('valida', async () => {
  await assert.rejects(ejecutar({ pass: P, fn: 'addMovimiento', args: [{ fecha: '2026-11-05', tipo: 'Gasto', descripcion: 'x', monto: 0, persona: 'EW' }] }), /monto/);
  await assert.rejects(ejecutar({ pass: P, fn: 'borrarTodo' }), /desconocida/);
});

test('corrige datos viejos: lo de la planilla queda pendiente, lo liquidado en la app se respeta', async () => {
  fs.writeFileSync(process.env.LOCAL_DATA_FILE, JSON.stringify({
    config: { dolar: 1550, socios: ['EW'], liquidadoHasta: 0 },
    movimientos: {
      a: { fecha: '2026-07-18', tipo: 'Gasto', descripcion: 'GP', moneda: 'USD', monto: 50, persona: 'EW', liquidado: true, origen: 'Planilla: fila 8', creado: 1 },
      b: { fecha: '2026-11-05', tipo: 'Gasto', descripcion: 'App', moneda: 'USD', monto: 5, persona: 'EW', liquidado: true, origen: 'App', creado: 2 }
    }
  }));
  const d = await ejecutar({ pass: P, fn: 'getData' });
  assert.deepStrictEqual(d.movimientos.map(m => [m.id, m.liquidado]), [['a', false], ['b', true]]);
  assert.strictEqual(JSON.parse(fs.readFileSync(process.env.LOCAL_DATA_FILE, 'utf8')).schema, 2);
});

test('registra devoluciones', async () => {
  fs.rmSync(process.env.LOCAL_DATA_FILE, { force: true });
  let d = await ejecutar({ pass: P, fn: 'addMovimiento', args: [{ fecha: '2026-11-15', tipo: 'Devolución', de: 'Caja común', persona: 'GCM', moneda: 'USD', monto: 500 }] });
  const dev = d.movimientos.find(m => m.tipo === 'Devolución');
  assert.deepStrictEqual([dev.de, dev.persona, dev.monto, dev.descripcion], ['Caja común', 'GCM', 500, 'Devolución Caja común → GCM']);
  await assert.rejects(ejecutar({ pass: P, fn: 'addMovimiento', args: [{ fecha: '2026-11-15', tipo: 'Devolución', de: 'EW', persona: 'EW', monto: 5 }] }), /distintos/);
  await assert.rejects(ejecutar({ pass: P, fn: 'addMovimiento', args: [{ fecha: '2026-11-15', tipo: 'Devolución', persona: 'EW', monto: 5 }] }), /quién hace/);
});

test('registra repartos de ganancia', async () => {
  const d = await ejecutar({ pass: P, fn: 'addMovimiento', args: [{ fecha: '2026-11-15', tipo: 'Reparto', de: 'Caja común', persona: 'JG', moneda: 'USD', monto: 1000 }] });
  const r = d.movimientos.find(m => m.tipo === 'Reparto');
  assert.deepStrictEqual([r.de, r.persona, r.monto, r.descripcion], ['Caja común', 'JG', 1000, 'Reparto de ganancia Caja común → JG']);
  await assert.rejects(ejecutar({ pass: P, fn: 'addMovimiento', args: [{ fecha: '2026-11-15', tipo: 'Reparto', de: 'Caja común', monto: 5 }] }), /qué socio/);
});

test('revierte y restaura movimientos', async () => {
  fs.rmSync(process.env.LOCAL_DATA_FILE, { force: true });
  let d = await ejecutar({ pass: P, fn: 'addMovimiento', args: [{ fecha: '2026-12-22', tipo: 'Devolución', de: 'Caja común', persona: 'GCM', moneda: 'USD', monto: 1779.87 }] });
  const dev = d.movimientos.find(m => m.tipo === 'Devolución');
  assert.strictEqual(dev.revertido, 0);
  d = await ejecutar({ pass: P, fn: 'revertirMovimiento', args: [dev.id] });
  assert.ok(d.movimientos.find(m => m.id === dev.id).revertido > 0);
  await assert.rejects(ejecutar({ pass: P, fn: 'revertirMovimiento', args: [dev.id] }), /ya estaba/);
  d = await ejecutar({ pass: P, fn: 'restaurarMovimiento', args: [dev.id] });
  assert.strictEqual(d.movimientos.find(m => m.id === dev.id).revertido, 0);
});

test('estudios: alta, asignar gastos y borrar', async () => {
  fs.rmSync(process.env.LOCAL_DATA_FILE, { force: true });
  let d = await ejecutar({ pass: P, fn: 'addEstudio', args: [{ nombre: 'Estudio Acme', fecha: '2026-12-01' }] });
  const e = d.estudios.find(x => x.nombre === 'Estudio Acme');
  assert.ok(e);
  await assert.rejects(ejecutar({ pass: P, fn: 'addEstudio', args: [{ nombre: 'estudio acme' }] }), /Ya hay/);
  d = await ejecutar({ pass: P, fn: 'addMovimiento', args: [{ fecha: '2026-12-02', tipo: 'Gasto', descripcion: 'Panel', moneda: 'USD', monto: 40, persona: 'EW', estudio: e.id }] });
  const g = d.movimientos.find(m => m.descripcion === 'Panel');
  assert.strictEqual(g.estudio, e.id);
  await assert.rejects(ejecutar({ pass: P, fn: 'addMovimiento', args: [{ fecha: '2026-12-02', tipo: 'Gasto', descripcion: 'X', monto: 1, persona: 'EW', estudio: 'nope' }] }), /no existe/);
  d = await ejecutar({ pass: P, fn: 'addMovimiento', args: [{ fecha: '2026-12-03', tipo: 'Ingreso', descripcion: 'Cobro Acme', moneda: 'USD', monto: 300, estudio: e.id }] });
  const ing = d.movimientos.find(m => m.descripcion === 'Cobro Acme');
  assert.strictEqual(ing.estudio, e.id);
  d = await ejecutar({ pass: P, fn: 'deleteMovimiento', args: [ing.id] });
  const viejo = d.movimientos.find(m => m.origen.startsWith('Planilla'));
  d = await ejecutar({ pass: P, fn: 'setEstudio', args: [viejo.id, e.id] });
  assert.strictEqual(d.movimientos.filter(m => m.estudio === e.id).length, 2);
  await assert.rejects(ejecutar({ pass: P, fn: 'deleteEstudio', args: [e.id] }), /2 movimientos/);
  await ejecutar({ pass: P, fn: 'setEstudio', args: [viejo.id, ''] });
  await ejecutar({ pass: P, fn: 'deleteMovimiento', args: [g.id] });
  d = await ejecutar({ pass: P, fn: 'deleteEstudio', args: [e.id] });
  assert.strictEqual(d.estudios.length, 0);
});
