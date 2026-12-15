import { useState } from 'react'

const entities = {
  electricity: ['Электричество', 'ts sensor_name pt p1 p2 p3 qt q1 q2 q3 st s1 s2 s3 i1 i2 i3 u1 u2 u3 frequency t'],
  climate: ['Климат', 'ts sensor_name temperature humidity co2 light motion'],
  meteo: ['Метеостанции', 'ts sensor_name temperature humidity baropressure dewpoint winddirection windspeed'],
  devices: ['Устройства', 'id name type room feeder'],
  rooms: ['Помещения', 'id number floor building unit description'],
  links: ['Связи помещений', 'room device feeder breaker'],
  types: ['Типы устройств', 'id name'],
  buildings: ['Здания', 'id name'],
  units: ['Подразделения', 'id name'],
  feeders: ['Линии питания', 'id name description'],
  breakers: ['Автоматы', 'id name feeder'],
}
const labels = {
  id: 'Идентификатор', name: 'Название', type: 'Тип', room: 'ID помещения', feeder: 'ID линии',
  device: 'ID устройства', breaker: 'ID автомата', unit: 'ID подразделения', building: 'ID здания',
  number: 'Номер', floor: 'Этаж', description: 'Описание',
}

export default function DatasetEditor({ profile, onChange, fields, inspection, onInspect, busy }) {
  const [key, setKey] = useState('electricity')
  const sets = profile.datasets
  const spec = sets[key]
  const measured = entities[key][1].includes('sensor_name')
  const mongo = spec?.kind === 'mongodb'
  const columns = inspection?.source_table === spec?.object ? inspection?.columns ?? [] : []
  const prefix = spec?.array ? spec.array + '[].' : ''
  const paths = columns.map(c => c.name).filter(Boolean).map(name => {
    if (!mongo) return name
    return prefix && name.startsWith(prefix) ? 'item.' + name.slice(prefix.length) : 'root.' + name
  }).filter(name => !name.includes('[]'))

  function update(value) {
    const next = { ...sets }
    if (value) next[key] = value
    else delete next[key]
    onChange('datasets', next)
  }
  function changeField(field, path) {
    const next = { ...spec.fields }
    if (path) next[field] = path
    else delete next[field]
    update({ ...spec, fields: next })
  }

  return <section className="aggregation-datasets">
    <h3>Наборы данных</h3>
    <p>Настройте электрические показания и устройства. Добавьте остальные наборы по необходимости.</p>
    <label>Набор<select value={key} onChange={event => setKey(event.target.value)}>
      {Object.entries(entities).map(([id, [label]]) => <option key={id} value={id}>{label}{sets[id] ? ' · добавлен' : ''}</option>)}
    </select></label>
    {!spec ? <button onClick={() => update({ kind: sets.electricity.kind, object: '', fields: {}, ...(measured ? { time:'date' } : {}) })}>Добавить набор</button> : <>
      <div className="aggregation-grid">
        <label>{mongo ? 'Коллекция набора' : 'Таблица набора'}<input list="source-tables" value={spec.object}
          onChange={e => update({ ...spec, object: e.target.value })} /></label>
        {mongo && <label>Массив объектов<input placeholder="Оставьте пустым для одного документа" value={spec.array ?? ''}
          onChange={e => { const next = { ...spec, array: e.target.value }; if (!next.array) delete next.array; update(next) }} /></label>}
        {measured && <label>Формат времени<select value={spec.time} onChange={e => update({ ...spec, time: e.target.value })}>
          <option value="date">Дата СУБД</option><option value="iso">ISO 8601</option>
          <option value="seconds">Unix, секунды</option><option value="milliseconds">Unix, миллисекунды</option>
        </select></label>}
      </div>
      <button disabled={busy || !spec.object} onClick={() => onInspect(spec.object)}>Обследовать набор</button>
      {key !== 'devices' && key !== 'electricity' && <button onClick={() => update(null)}>Удалить набор из профиля</button>}
      {mongo && <p>Для вложенных полей укажите root.device.code, для полей элемента массива — item.time. Проверка выборки не гарантирует полноту данных.</p>}
      {key === 'links' && <p>Укажите помещение и ровно один ключ связи — устройство, линию или автомат.</p>}
      {key === 'devices' && <p>Поле room задаёт место установки. Потребители задаются в наборе «Связи помещений». Типы — electricity, climate, meteo.</p>}
      <datalist id="mapped-fields">{paths.map(path => <option key={path} value={path} />)}</datalist>
      <div className="aggregation-grid">
        {entities[key][1].split(' ').map(field => <div key={field}>
          <label>{fields[field] ?? labels[field] ?? field} ({field})<input list="mapped-fields"
            value={spec.fields[field] ?? ''} onChange={e => changeField(field, e.target.value)} /></label>
          {key === 'electricity' && spec.fields[field] && !['ts','sensor_name'].includes(field) &&
            <label>Множитель {field}<input type="number" step="any" value={profile.scales[field] ?? 1}
              onChange={e => onChange('scales', { ...profile.scales, [field]:e.target.value })} /></label>}
        </div>)}
      </div>
    </>}
  </section>
}
