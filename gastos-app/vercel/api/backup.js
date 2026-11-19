import { datosParaBackup } from '../lib/app.js';
import { generarBackup } from '../lib/backup.js';

export default async function handler(req, res) {
  res.setHeader('Cache-Control', 'no-store');
  if (req.method !== 'POST') { res.status(405).json({ error: 'Usá POST.' }); return; }
  try {
    const body = typeof req.body === 'string' ? JSON.parse(req.body || '{}') : (req.body || {});
    const buf = await generarBackup(await datosParaBackup(body.pass));
    const fecha = new Date().toISOString().slice(0, 10);
    res.setHeader('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet');
    res.setHeader('Content-Disposition', `attachment; filename="gastos-backup-${fecha}.xlsx"`);
    res.status(200).send(buf);
  } catch (e) {
    res.status(e.status || 400).json({ error: e.message || String(e) });
  }
}
