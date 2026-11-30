const http = require('http');
const PORT = process.env.PORT || 3000;
const dbUrl = process.env.DATABASE_URL;
http.createServer((req, res) => {
  res.end(JSON.stringify({ ok: true, db: Boolean(dbUrl), greeting: process.env.GREETING || 'hi' }));
}).listen(PORT, () => console.log('listening on ' + PORT));
