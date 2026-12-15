// Inside the disposable container only. Bootstrap via the localhost exception.
const admin = db.getSiblingDB('admin')
const customer = db.getSiblingDB('customer')
if (!db.hello().isWritablePrimary) {
  assert(rs.initiate({_id: 'fixture', members: [{_id: 0, host: 'mongo:27017'}]}).ok)
  for (let i = 0; i < 60 && !db.hello().isWritablePrimary; i++) sleep(500)
  assert(db.hello().isWritablePrimary)
}
try {
  admin.auth('fixture', 'test-only')
} catch {
  admin.createUser({user: 'fixture', pwd: 'test-only', roles: ['root']})
  assert(admin.auth('fixture', 'test-only'))
}
if (!customer.getUser('reader')) {
  customer.createUser({user: 'reader', pwd: 'read-only', roles: ['read']})
}
customer.probe.replaceOne({_id: 1}, {_id: 1, value: 42}, {upsert: true})
const readings = [
  ['14T23:30', 100, 200, 700],
  ['15T00:30', 100, 200, 700],
  ['15T00:30', 100, 200, 700],
  ['15T01:30', 0, 0, 0],
  ['15T03:00', 100, 200, null],
].map(([time, a, b, c]) => ({
  time: new Date('2026-10-' + time + ':00+03:00'), values: {a, b, c},
}))
const device = {code: 'Meter A'}
const rooms = [{room: '101'}, {room: '102'}]
for (const name of ['samples', 'packets', 'links']) customer[name].deleteMany({})
customer.samples.insertMany(readings.map(row => ({device, ...row})))
customer.links.insertMany(rooms.map(row => ({device, ...row})))
customer.packets.insertOne({device, readings, rooms})
customer.devices.deleteMany({})
customer.rooms.deleteMany({})
customer.devices.insertOne({device, kind: 'electricity'})
customer.rooms.insertMany(rooms.map(r => ({...r})))
const reader = new Mongo('mongodb://reader:read-only@mongo:27017/customer?replicaSet=fixture')
const view = reader.getDB('customer')
const packet = view.packets.findOne()
assert(view.samples.countDocuments() === 5 && packet.readings.length === 5)
assert(view.links.countDocuments() === 2 && packet.rooms.length === 2)
const result = view.runCommand({
  find: 'probe', filter: {_id: 1}, readConcern: {level: 'snapshot'}
})
assert(result.ok && result.cursor.firstBatch[0].value === 42)
try {
  view.probe.insertOne({value: 0})
  throw new Error('Reader unexpectedly has write access')
} catch (error) {
  if (error.code !== 13) throw error
}
print('Snapshot OK, write denied')
