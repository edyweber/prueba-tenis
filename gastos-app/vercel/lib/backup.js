/**
 * Backup en Excel: todos los movimientos + configuración + un resumen con FÓRMULAS,
 * así el archivo sigue mostrando saldos aunque la app no exista más.
 */
import ExcelJS from 'exceljs';
import { CAJA } from './app.js';

const HEAD = { font: { bold: true, color: { argb: 'FFFFFFFF' } }, fill: { type: 'pattern', pattern: 'solid', fgColor: { argb: 'FF2F5BEA' } } };
const USD = '"US$" #,##0.00;-"US$" #,##0.00';
const AZUL = { color: { argb: 'FF1D4ED8' }, bold: true };

function header(ws, row) { ws.getRow(row).eachCell(c => { c.font = HEAD.font; c.fill = HEAD.fill; }); }

export async function generarBackup({ state, vista }) {
  const wb = new ExcelJS.Workbook();
  wb.creator = 'Gastos y cuentas';
  wb.created = new Date();
  const dolar = vista.config.dolar;
  const socios = vista.config.socios;
  const enUSD = m => (m.moneda === 'ARS' ? m.monto / dolar : m.monto);
  const r2 = n => Math.round(n * 100) / 100;
  // Pestañas en este orden: Resumen, Movimientos, Estudios, Configuración, Léeme
  const estudios = vista.estudios || [];
  const nombreEstudio = id => (estudios.find(e => e.id === id) || {}).nombre || '';
  const ws = wb.addWorksheet('Resumen');
  const wm = wb.addWorksheet('Movimientos', { views: [{ state: 'frozen', ySplit: 1 }] });
  const we = wb.addWorksheet('Estudios', { views: [{ state: 'frozen', ySplit: 1 }] });
  const wc = wb.addWorksheet('Configuración');
  // Los revertidos no cuentan: van aparte, en la hoja "Revertidos".
  const revertidos = vista.movimientos.filter(m => m.revertido);
  const wr = wb.addWorksheet('Revertidos');
  const wl = wb.addWorksheet('Léeme');
  wr.columns = [{ header: 'Fecha', width: 12 }, { header: 'Tipo', width: 12 }, { header: 'Descripción', width: 42 },
    { header: 'De', width: 14 }, { header: 'Persona', width: 14 }, { header: 'Moneda', width: 9 }, { header: 'Monto', width: 14 },
    { header: 'Nota', width: 40 }, { header: 'Revertido el', width: 14 }, { header: 'ID', width: 16 }];
  header(wr, 1);
  revertidos.forEach(m => {
    const row = wr.addRow([m.fecha ? new Date(m.fecha + 'T00:00:00Z') : '', m.tipo, m.descripcion, m.de || '', m.persona || CAJA,
      m.moneda, m.monto, m.nota, new Date(m.revertido), m.id]);
    row.getCell(1).numFmt = 'dd/mm/yyyy'; row.getCell(9).numFmt = 'dd/mm/yyyy hh:mm';
  });

  // ---------------- Configuración
  wc.columns = [{ width: 26 }, { width: 40 }];
  wc.addRow(['Clave', 'Valor']); header(wc, 1);
  wc.addRow(['Dólar (ARS por USD)', dolar]);
  wc.addRow(['Socios (separados por coma)', socios.join(', ')]);
  wc.addRow(['Liquidado hasta (ms)', state.config.liquidadoHasta || 0]);
  wc.addRow(['Personas', (state.config.personas || []).join(', ')]);
  wc.addRow(['Backup generado', new Date().toISOString()]);
  const DOLAR = "'Configuración'!$B$2";

  // ---------------- Movimientos (todo lo necesario para reconstruir la app)
  wm.columns = [
    { header: 'Fecha', width: 12 }, { header: 'Tipo', width: 12 }, { header: 'Descripción', width: 42 },
    { header: 'De', width: 14 }, { header: 'Persona', width: 14 }, { header: 'Moneda', width: 9 },
    { header: 'Monto', width: 14 }, { header: 'Monto USD', width: 14 }, { header: 'Nota', width: 40 },
    { header: 'Liquidado', width: 10 }, { header: 'Origen', width: 20 }, { header: 'ID', width: 16 }, { header: 'Creado (ms)', width: 16 },
    { header: 'Estudio', width: 24 }
  ];
  header(wm, 1);
  const movs = vista.movimientos.filter(m => !m.revertido).sort((a, b) => (a.fecha || '').localeCompare(b.fecha || ''));
  movs.forEach((m, i) => {
    const r = i + 2;
    const raw = state.movimientos[m.id] || {};
    const row = wm.addRow([
      m.fecha ? new Date(m.fecha + 'T00:00:00Z') : '', m.tipo, m.descripcion, m.de || '', m.persona || CAJA, m.moneda,
      m.monto, { formula: `IF(F${r}="ARS",G${r}/${DOLAR},G${r})`, result: r2(enUSD(m)) }, m.nota,
      m.liquidado ? 'Sí' : 'No', m.origen, m.id, Number(raw.creado) || 0, nombreEstudio(m.estudio)
    ]);
    row.getCell(1).numFmt = 'dd/mm/yyyy';
    row.getCell(7).numFmt = '#,##0.00';
    row.getCell(8).numFmt = USD;
  });
  wm.autoFilter = { from: 'A1', to: 'N1' };

  // ---------------- Estudios: gastos, ingresos y resultado de cada estudio (columna Estudio de Movimientos)
  we.columns = [{ header: 'Estudio', width: 30 }, { header: 'Fecha', width: 12 }, { header: 'Nota', width: 40 },
    { header: 'Gastos USD', width: 16 }, { header: 'Ingresos USD', width: 16 }, { header: 'Resultado USD', width: 16 }, { header: 'ID', width: 16 }];
  header(we, 1);
  estudios.forEach((e, i) => {
    const r = i + 2;
    const t = tipo => r2(movs.filter(m => m.tipo === tipo && m.estudio === e.id).reduce((a, m) => a + enUSD(m), 0));
    const f = tipo => `SUMIFS(Movimientos!$H:$H,Movimientos!$B:$B,"${tipo}",Movimientos!$N:$N,$A${r})`;
    const row = we.addRow([e.nombre, e.fecha ? new Date(e.fecha + 'T00:00:00Z') : '', e.nota,
      { formula: f('Gasto'), result: t('Gasto') }, { formula: f('Ingreso'), result: t('Ingreso') },
      { formula: `E${r}-D${r}`, result: r2(t('Ingreso') - t('Gasto')) }, e.id]);
    row.getCell(2).numFmt = 'dd/mm/yyyy';
    [4, 5, 6].forEach(c => { row.getCell(c).numFmt = USD; });
    row.getCell(4).font = { color: { argb: 'FFC4320A' } }; row.getCell(5).font = { color: { argb: 'FF067647' } }; row.getCell(6).font = AZUL;
  });

  // ---------------- Resumen con fórmulas
  ws.columns = [{ width: 30 }, { width: 18 }, { width: 18 }, { width: 18 }, { width: 18 }];
  const T = 'Movimientos!$B:$B', D = 'Movimientos!$D:$D', P = 'Movimientos!$E:$E', U = 'Movimientos!$H:$H', L = 'Movimientos!$J:$J';
  const sumifs = (...c) => `SUMIFS(${U},${c.join(',')})`;
  const val = { // mismos cálculos que la app, para mostrar el valor aunque el visor no recalcule
    g: m => m.tipo === 'Gasto', i: m => m.tipo === 'Ingreso', d: m => m.tipo === 'Devolución', p: m => m.tipo === 'Reparto'
  };
  const tot = f => r2(movs.filter(f).reduce((a, m) => a + enUSD(m), 0));
  const gastos = tot(val.g), ingresos = tot(val.i), ganancia = r2(ingresos - gastos);

  ws.addRow(['Gastos y cuentas — backup del ' + new Date().toLocaleDateString('es-AR', { timeZone: 'America/Argentina/Buenos_Aires' })]).font = { bold: true, size: 14 };
  ws.addRow(['Todo en dólares. Las fórmulas leen la hoja Movimientos: si agregás filas ahí, esto se recalcula.']).font = { italic: true, color: { argb: 'FF667085' } };
  ws.addRow([]);
  ws.addRow(['Gastos totales', { formula: sumifs(T, '"Gasto"'), result: gastos }]);
  ws.addRow(['Ingresos totales', { formula: sumifs(T, '"Ingreso"'), result: ingresos }]);
  ws.addRow(['Resultado (ingresos − gastos)', { formula: 'B5-B4', result: ganancia }]);
  ws.getCell('B4').font = { color: { argb: 'FFC4320A' }, bold: true };
  ws.getCell('B5').font = { color: { argb: 'FF067647' }, bold: true };
  ws.getCell('B6').font = AZUL;
  ['B4', 'B5', 'B6'].forEach(c => { ws.getCell(c).numFmt = USD; });

  // Gastos a devolver (solo no liquidados)
  ws.addRow([]);
  ws.addRow(['Gastos a devolver a cada socio']).font = { bold: true, size: 12 };
  const h1 = ws.addRow(['Socio', 'Pagó', 'Le devolvieron', 'Devolvió a otros', 'Falta devolver']); header(ws, h1.number);
  socios.forEach(s => {
    const r = ws.rowCount + 1;
    const pend = movs.filter(m => !m.liquidado);
    const pago = r2(pend.filter(m => val.g(m) && m.persona === s).reduce((a, m) => a + enUSD(m), 0));
    const recibio = r2(pend.filter(m => val.d(m) && m.persona === s).reduce((a, m) => a + enUSD(m), 0));
    const hizo = r2(pend.filter(m => val.d(m) && m.de === s).reduce((a, m) => a + enUSD(m), 0));
    const row = ws.addRow([s,
      { formula: sumifs(T, '"Gasto"', P, `$A${r}`, L, '"No"'), result: pago },
      { formula: sumifs(T, '"Devolución"', P, `$A${r}`, L, '"No"'), result: recibio },
      { formula: sumifs(T, '"Devolución"', D, `$A${r}`, L, '"No"'), result: hizo },
      { formula: `B${r}-C${r}+D${r}`, result: r2(pago - recibio + hizo) }]);
    [2, 3, 4, 5].forEach(c => { row.getCell(c).numFmt = USD; });
    row.getCell(5).font = { bold: true };
  });

  // Reparto de ganancia
  ws.addRow([]);
  ws.addRow(['Reparto de ganancia']).font = { bold: true, size: 12 };
  const rCorr = ws.rowCount + 1;
  const corresponde = socios.length ? r2(ganancia / socios.length) : 0;
  const rc = ws.addRow(['Le corresponde a cada socio', { formula: `B6/${socios.length || 1}`, result: corresponde }]);
  rc.getCell(2).numFmt = USD; rc.getCell(2).font = AZUL;
  const h2 = ws.addRow(['Socio', 'Le corresponde', 'Ya cobró', 'Falta cobrar']); header(ws, h2.number);
  socios.forEach(s => {
    const r = ws.rowCount + 1;
    const cobro = r2(movs.filter(m => val.p(m) && m.persona === s).reduce((a, m) => a + enUSD(m), 0) -
      movs.filter(m => val.p(m) && m.de === s).reduce((a, m) => a + enUSD(m), 0));
    const row = ws.addRow([s, { formula: `$B$${rCorr}`, result: corresponde },
      { formula: `${sumifs(T, '"Reparto"', P, `$A${r}`)}-${sumifs(T, '"Reparto"', D, `$A${r}`)}`, result: cobro },
      { formula: `B${r}-C${r}`, result: r2(corresponde - cobro) }]);
    [2, 3, 4].forEach(c => { row.getCell(c).numFmt = USD; });
    row.getCell(4).font = { bold: true };
  });

  // Caja común
  ws.addRow([]);
  const caja = r2(
    movs.filter(m => val.i(m) && (!m.persona || m.persona === CAJA)).reduce((a, m) => a + enUSD(m), 0)
    - movs.filter(m => val.g(m) && !socios.includes(m.persona)).reduce((a, m) => a + enUSD(m), 0)
    - movs.filter(m => (val.d(m) || val.p(m)) && (!m.de || m.de === CAJA)).reduce((a, m) => a + enUSD(m), 0)
    + movs.filter(m => (val.d(m) || val.p(m)) && m.persona === CAJA).reduce((a, m) => a + enUSD(m), 0));
  const C = `"${CAJA}"`;
  const rcaja = ws.addRow(['Plata en la caja común', { formula:
    `${sumifs(T, '"Ingreso"', P, C)}-${sumifs(T, '"Gasto"', P, C)}-${sumifs(T, '"Devolución"', D, C)}-${sumifs(T, '"Reparto"', D, C)}+${sumifs(T, '"Devolución"', P, C)}+${sumifs(T, '"Reparto"', P, C)}`,
    result: caja }]);
  rcaja.getCell(1).font = { bold: true }; rcaja.getCell(2).numFmt = USD; rcaja.getCell(2).font = { bold: true };

  // ---------------- Léeme
  wl.getColumn(1).width = 110;
  [
    'BACKUP DE "GASTOS Y CUENTAS"',
    '',
    'Este archivo tiene TODOS los datos de la app. Con él se pueden ver los saldos sin la app y reconstruirla.',
    '',
    'Hojas:',
    '• Resumen: totales, gastos a devolver, reparto de ganancia y caja común, con fórmulas sobre la hoja Movimientos.',
    '• Movimientos: un renglón por movimiento. Monto USD = Monto, o Monto / Dólar si la moneda es ARS.',
    '• Estudios: cada estudio con sus gastos, ingresos y resultado en dólares (fórmulas sobre la columna Estudio de Movimientos).',
    '• Revertidos: movimientos anulados por error. Quedan como registro pero NO cuentan en ningún cálculo.',
    '• Configuración: cotización del dólar y socios.',
    '',
    'Tipos de movimiento:',
    '• Gasto: lo pagó "Persona" de su bolsillo ("Caja común" si no tiene socio).',
    '• Ingreso: lo cobró "Persona" ("Caja común" = cuenta común).',
    '• Devolución: "De" le devuelve a "Persona" lo que gastó. No es gasto ni ingreso.',
    '• Reparto: "De" (normalmente la caja común) le paga a "Persona" parte de la ganancia. No es gasto ni ingreso.',
    '',
    'Cálculos:',
    '• Resultado = ingresos − gastos.',
    '• Falta devolver (por socio) = gastos que pagó − devoluciones que recibió + devoluciones que hizo (solo movimientos no liquidados).',
    '• Le corresponde de la ganancia = resultado / cantidad de socios. Falta cobrar = le corresponde − repartos cobrados.',
    '• Caja común = ingresos a la caja − gastos de la caja − devoluciones y repartos que salieron de la caja.'
  ].forEach((t, i) => { const c = wl.getCell(i + 1, 1); c.value = t; if (i === 0) c.font = { bold: true, size: 14 }; });

  return Buffer.from(await wb.xlsx.writeBuffer());
}
