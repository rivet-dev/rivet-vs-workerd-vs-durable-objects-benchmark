// A loopback S3 endpoint for the workerd cluster, backed by Azure Blob.
//
// workerd's cluster stores objects only in S3 or Cloud Storage buckets, while
// the Rivet runs store in Azure Blob. This gateway lets workerd use the same
// Blob service, so both platforms are counted by the same Azure request
// counters. Every S3 call becomes exactly one Blob call, never more:
//
//   GetObject              -> Get Blob             (GET class)
//   HeadObject             -> Get Blob Properties  (GET class)
//   PutObject              -> Put Blob             (PUT class)
//   DeleteObject           -> Delete Blob          (free)
//   ListObjectsV2          -> List Blobs           (LIST class)
//   UploadPart             -> Put Block            (PUT class)
//   CompleteMultipartUpload-> Put Block List       (PUT class)
//   ListParts              -> Get Block List       (GET class)
//   CreateMultipartUpload / AbortMultipartUpload are answered locally: Blob
//   has no upload object to create, and uncommitted blocks expire by themselves.
//
// S3 preconditions (If-Match, If-None-Match: *) map onto Blob's own ETag
// preconditions, which workerd's object leases depend on.
// Usage: node s3-to-azure.mjs --listen 127.0.0.1:9000 --counts counts.ndjson
// Environment: AZURE_STORAGE_ACCOUNT, AZURE_STORAGE_CONTAINER, AZURE_STORAGE_SAS.
import http from 'node:http';
import https from 'node:https';
import fs from 'node:fs';
import crypto from 'node:crypto';
import { parseArgs } from 'node:util';

const { values: args } = parseArgs({ options: { listen: { type: 'string', default: '127.0.0.1:9000' }, counts: { type: 'string' } } });
const account = process.env.AZURE_STORAGE_ACCOUNT, container = process.env.AZURE_STORAGE_CONTAINER;
const sas = (process.env.AZURE_STORAGE_SAS || '').replace(/^\?/, '');
if (!account || !container || !sas) throw Error('Set AZURE_STORAGE_ACCOUNT, AZURE_STORAGE_CONTAINER and AZURE_STORAGE_SAS');
const host = `${account}.blob.core.windows.net`;
const agent = new https.Agent({ keepAlive: true, maxSockets: 2048, maxFreeSockets: 512 });
const VERSION = '2023-11-03';
const MAX_BODY = 512 * 1024 * 1024;

// Per-minute counts of S3 calls received and Blob calls sent, for audit next to Azure's own counters.
const counts = new Map();
function count(s3, blob, status, code) {
  const minute = Math.floor(Date.now() / 60000) * 60000;
  if (!counts.has(minute)) counts.set(minute, {});
  const bucket = counts.get(minute);
  const name = code ? `${s3}|${blob}|${status}|${code}` : `${s3}|${blob}|${status}`;
  bucket[name] = (bucket[name] || 0) + 1;
}
const countStream = args.counts ? fs.createWriteStream(args.counts, { flags: 'a' }) : null;
setInterval(() => {
  const now = Math.floor(Date.now() / 60000) * 60000;
  for (const [minute, value] of counts) {
    if (minute >= now) continue;
    countStream?.write(JSON.stringify({ minute_ms: minute, calls: value }) + '\n');
    counts.delete(minute);
  }
}, 5000).unref();

const xmlEscape = s => s.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;' }[c]));
const xmlUnescape = s => s.replace(/&(amp|lt|gt|quot|apos|#\d+|#x[0-9a-f]+);/gi, (_, e) => ({ amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" }[e.toLowerCase()] ?? String.fromCodePoint(e[1].toLowerCase() === 'x' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10))));
const elements = (xml, tag) => [...xml.matchAll(new RegExp(`<${tag}>([\\s\\S]*?)</${tag}>`, 'g'))].map(m => m[1]);
const first = (xml, tag) => elements(xml, tag)[0];
const quoted = etag => etag.startsWith('"') ? etag : `"${etag}"`;
const blobPath = key => '/' + container + '/' + key.split('/').map(encodeURIComponent).join('/');

// Azure metadata names must be identifiers; S3 names may hold '-'. Encode reversibly.
const metaToAzure = name => 'm_' + name.replace(/_/g, '_5f').replace(/-/g, '_2d');
const metaFromAzure = name => name.startsWith('m_') ? name.slice(2).replace(/_2d/g, '-').replace(/_5f/g, '_') : name;
const CONTENT = { 'content-type': 'x-ms-blob-content-type', 'content-encoding': 'x-ms-blob-content-encoding', 'content-language': 'x-ms-blob-content-language', 'content-disposition': 'x-ms-blob-content-disposition', 'cache-control': 'x-ms-blob-cache-control' };

function azure(method, path, query, headers, body) {
  const search = (query ? query + '&' : '') + sas;
  return new Promise((resolve, reject) => {
    const request = https.request({ host, method, path: `${path}?${search}`, agent, headers: { 'x-ms-version': VERSION, 'x-ms-date': new Date().toUTCString(), ...headers, ...(body ? { 'content-length': body.length } : (method === 'PUT' ? { 'content-length': 0 } : {})) } }, response => {
      const chunks = [];
      response.on('data', c => chunks.push(c));
      response.on('end', () => resolve({ status: response.statusCode, headers: response.headers, body: Buffer.concat(chunks) }));
      response.on('error', reject);
    });
    request.setTimeout(60000, () => request.destroy(Error('azure_timeout')));
    request.on('error', reject);
    request.end(body);
  });
}

function s3Error(res, status, code, message = code) {
  res.writeHead(status, { 'content-type': 'application/xml' });
  res.end(`<?xml version="1.0" encoding="UTF-8"?><Error><Code>${code}</Code><Message>${xmlEscape(message)}</Message></Error>`);
}

// Azure errors keep their status; the S3 code is what workerd logs.
function passError(res, upstream) {
  const code = upstream.headers['x-ms-error-code'] || (upstream.status === 404 ? 'NoSuchKey' : upstream.status === 412 ? 'PreconditionFailed' : 'AzureError');
  s3Error(res, upstream.status, upstream.status === 404 ? 'NoSuchKey' : upstream.status === 412 ? 'PreconditionFailed' : code, code);
}

function objectHeaders(upstream) {
  const out = {};
  for (const name of ['etag', 'last-modified', 'content-length', 'content-range', 'content-type', 'content-encoding', 'content-language', 'content-disposition', 'cache-control', 'date', 'accept-ranges']) {
    if (upstream.headers[name] !== undefined) out[name] = upstream.headers[name];
  }
  for (const [name, value] of Object.entries(upstream.headers)) {
    if (name.startsWith('x-ms-meta-')) out['x-amz-meta-' + metaFromAzure(name.slice(10))] = value;
  }
  return out;
}

async function readBody(req) {
  const chunks = []; let size = 0;
  for await (const chunk of req) { size += chunk.length; if (size > MAX_BODY) throw Object.assign(Error('too_large'), { status: 413 }); chunks.push(chunk); }
  return Buffer.concat(chunks);
}

const blockId = (upload, n) => Buffer.from(`${upload}-${String(n).padStart(5, '0')}`).toString('base64');

async function list(req, res, query) {
  const prefix = query.get('prefix') || '', delimiter = query.get('delimiter'), startAfter = query.get('start-after');
  const max = Math.min(Number(query.get('max-keys') || 1000), 5000);
  const params = new URLSearchParams({ restype: 'container', comp: 'list', maxresults: String(max) });
  if (prefix) params.set('prefix', prefix);
  if (delimiter) params.set('delimiter', delimiter);
  if (query.get('continuation-token')) params.set('marker', query.get('continuation-token'));
  const upstream = await azure('GET', '/' + container, params.toString(), {});
  count('ListObjectsV2', 'ListBlobs', upstream.status, upstream.headers['x-ms-error-code']);
  if (upstream.status !== 200) return passError(res, upstream);
  const xml = upstream.body.toString();
  let contents = '';
  for (const blob of elements(first(xml, 'Blobs') || '', 'Blob')) {
    const key = xmlUnescape(first(blob, 'Name'));
    // Blob has no start-after; an S3 listing that names one skips those keys here.
    if (startAfter && key <= startAfter) continue;
    const props = first(blob, 'Properties') || '';
    const modified = new Date(first(props, 'Last-Modified')).toISOString();
    contents += `<Contents><Key>${xmlEscape(key)}</Key><LastModified>${modified}</LastModified><ETag>${xmlEscape(quoted(xmlUnescape(first(props, 'Etag'))))}</ETag><Size>${first(props, 'Content-Length')}</Size><StorageClass>STANDARD</StorageClass></Contents>`;
  }
  let prefixes = '';
  for (const p of elements(first(xml, 'Blobs') || '', 'BlobPrefix')) prefixes += `<CommonPrefixes><Prefix>${xmlEscape(xmlUnescape(first(p, 'Name')))}</Prefix></CommonPrefixes>`;
  const next = first(xml, 'NextMarker');
  const truncated = next ? `<IsTruncated>true</IsTruncated><NextContinuationToken>${xmlEscape(xmlUnescape(next))}</NextContinuationToken>` : '<IsTruncated>false</IsTruncated>';
  res.writeHead(200, { 'content-type': 'application/xml', date: upstream.headers.date });
  res.end(`<?xml version="1.0" encoding="UTF-8"?><ListBucketResult><Name>${xmlEscape(container)}</Name><Prefix>${xmlEscape(prefix)}</Prefix><MaxKeys>${max}</MaxKeys>${truncated}${contents}${prefixes}</ListBucketResult>`);
}

async function handle(req, res) {
  const url = new URL(req.url, 'http://gateway');
  const query = url.searchParams;
  // Path style: /<bucket>/<key>. The bucket name maps to the configured container.
  const [, , ...rest] = url.pathname.split('/');
  const key = rest.map(decodeURIComponent).join('/');
  const method = req.method;
  if (!key && method === 'GET' && query.get('list-type') === '2') return list(req, res, query);
  if (!key) return s3Error(res, 400, 'InvalidRequest', 'Unsupported bucket call');
  const path = blobPath(key);

  if (method === 'POST' && query.has('uploads')) {
    const upload = crypto.randomBytes(12).toString('hex');
    count('CreateMultipartUpload', 'none', 200);
    res.writeHead(200, { 'content-type': 'application/xml', date: new Date().toUTCString() });
    return res.end(`<?xml version="1.0" encoding="UTF-8"?><InitiateMultipartUploadResult><Key>${xmlEscape(key)}</Key><UploadId>${upload}</UploadId></InitiateMultipartUploadResult>`);
  }
  if (method === 'PUT' && query.has('uploadId')) {
    const id = blockId(query.get('uploadId'), Number(query.get('partNumber')));
    const upstream = await azure('PUT', path, new URLSearchParams({ comp: 'block', blockid: id }).toString(), {}, await readBody(req));
    count('UploadPart', 'PutBlock', upstream.status, upstream.headers['x-ms-error-code']);
    if (upstream.status !== 201) return passError(res, upstream);
    res.writeHead(200, { etag: `"${id}"`, date: upstream.headers.date }); return res.end();
  }
  if (method === 'POST' && query.has('uploadId')) {
    const xml = (await readBody(req)).toString();
    const ids = elements(xml, 'Part').map(p => xmlUnescape(first(p, 'ETag')).replace(/"/g, ''));
    const list = `<?xml version="1.0" encoding="utf-8"?><BlockList>${ids.map(id => `<Latest>${id}</Latest>`).join('')}</BlockList>`;
    const headers = {};
    const upstream = await azure('PUT', path, 'comp=blocklist', headers, Buffer.from(list));
    count('CompleteMultipartUpload', 'PutBlockList', upstream.status, upstream.headers['x-ms-error-code']);
    if (upstream.status !== 201) return passError(res, upstream);
    res.writeHead(200, { 'content-type': 'application/xml', etag: upstream.headers.etag, date: upstream.headers.date });
    return res.end(`<?xml version="1.0" encoding="UTF-8"?><CompleteMultipartUploadResult><Key>${xmlEscape(key)}</Key><ETag>${xmlEscape(upstream.headers.etag)}</ETag></CompleteMultipartUploadResult>`);
  }
  if (method === 'DELETE' && query.has('uploadId')) { count('AbortMultipartUpload', 'none', 204); res.writeHead(204); return res.end(); }
  if (method === 'GET' && query.has('uploadId')) {
    const upload = query.get('uploadId');
    const upstream = await azure('GET', path, 'comp=blocklist&blocklisttype=uncommitted', {});
    count('ListParts', 'GetBlockList', upstream.status, upstream.headers['x-ms-error-code']);
    if (upstream.status !== 200 && upstream.status !== 404) return passError(res, upstream);
    let parts = '';
    for (const block of elements(upstream.body.toString(), 'Block')) {
      const id = first(block, 'Name'), name = Buffer.from(id, 'base64').toString();
      if (!name.startsWith(upload + '-')) continue;
      parts += `<Part><PartNumber>${Number(name.slice(upload.length + 1))}</PartNumber><ETag>&quot;${id}&quot;</ETag><Size>${first(block, 'Size')}</Size></Part>`;
    }
    res.writeHead(200, { 'content-type': 'application/xml' });
    return res.end(`<?xml version="1.0" encoding="UTF-8"?><ListPartsResult><IsTruncated>false</IsTruncated>${parts}</ListPartsResult>`);
  }
  if (method === 'GET' || method === 'HEAD') {
    const headers = {};
    if (req.headers.range) headers['x-ms-range'] = req.headers.range;
    const upstream = await azure(method, path, '', headers);
    count(method === 'GET' ? 'GetObject' : 'HeadObject', method === 'GET' ? 'GetBlob' : 'GetBlobProperties', upstream.status, upstream.headers['x-ms-error-code']);
    if (upstream.status !== 200 && upstream.status !== 206) return method === 'HEAD' ? (res.writeHead(upstream.status), res.end()) : passError(res, upstream);
    res.writeHead(upstream.status, objectHeaders(upstream));
    return res.end(method === 'GET' ? upstream.body : undefined);
  }
  if (method === 'PUT') {
    if (req.headers['x-amz-copy-source']) return s3Error(res, 501, 'NotImplemented', 'CopyObject');
    const headers = { 'x-ms-blob-type': 'BlockBlob' };
    if (req.headers['if-none-match']) headers['if-none-match'] = req.headers['if-none-match'];
    if (req.headers['if-match']) headers['if-match'] = quoted(req.headers['if-match']);
    for (const [name, value] of Object.entries(req.headers)) {
      if (CONTENT[name]) headers[CONTENT[name]] = value;
      else if (name.startsWith('x-amz-meta-')) headers['x-ms-meta-' + metaToAzure(name.slice(11))] = value;
    }
    const upstream = await azure('PUT', path, '', headers, await readBody(req));
    count('PutObject', 'PutBlob', upstream.status, upstream.headers['x-ms-error-code']);
    if (upstream.status !== 201) {
      // Blob answers an If-None-Match: * conflict 409 BlobAlreadyExists; S3 answers 412.
      if (upstream.status === 409 && headers['if-none-match']) return s3Error(res, 412, 'PreconditionFailed');
      return passError(res, upstream);
    }
    res.writeHead(200, { etag: upstream.headers.etag, date: upstream.headers.date }); return res.end();
  }
  if (method === 'DELETE') {
    const upstream = await azure('DELETE', path, '', {});
    count('DeleteObject', 'DeleteBlob', upstream.status, upstream.headers['x-ms-error-code']);
    if (upstream.status !== 202 && upstream.status !== 404) return passError(res, upstream);
    res.writeHead(204, { date: upstream.headers.date }); return res.end();
  }
  s3Error(res, 501, 'NotImplemented', `${method} ${url.search}`);
}

const [listenHost, listenPort] = args.listen.split(':');
const server = http.createServer((req, res) => {
  handle(req, res).catch(error => {
    count('any', 'failed', 0, error.status ? 'too_large' : String(error.code || error.message));
    if (res.headersSent) return res.destroy();
    // A failed connection to Azure is a temporary refusal: workerd sends the request again.
    s3Error(res, error.status || 503, error.status ? 'EntityTooLarge' : 'SlowDown', String(error.message));
  });
});
server.keepAliveTimeout = 65000;
server.listen(Number(listenPort), listenHost, () => console.log(JSON.stringify({ type: 'ready', listen: args.listen, account, container })));
function stop() { for (const [minute, value] of counts) countStream?.write(JSON.stringify({ minute_ms: minute, calls: value }) + '\n'); counts.clear(); server.close(); countStream?.end(); setTimeout(() => process.exit(0), 500); }
process.on('SIGTERM', stop); process.on('SIGINT', stop);
