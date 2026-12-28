import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { describe, it } from 'node:test';

const require = createRequire(import.meta.url);
const { NetHunt } = require('../dist/nodes/NetHunt/NetHunt.node.js');
const { NetHuntTrigger } = require('../dist/nodes/NetHunt/NetHuntTrigger.node.js');
const { NetHuntApi } = require('../dist/credentials/NetHuntApi.credentials.js');

/** Just enough of n8n around a node: parameters in, requests out. */
function context({
	parameters = [{}],
	answer = {},
	mode = 'trigger',
	state = {},
	tolerant = false,
	workflow = crypto.randomUUID(),
}) {
	const requests = [];
	const read = (name, item) =>
		name.split('.').reduce((value, key) => value?.[key], parameters[item] ?? parameters[0]);
	return {
		requests,
		state,
		getInputData: () => parameters.map(() => ({ json: {} })),
		getNodeParameter: (name, itemOrDefault, fallback) => {
			const item = typeof itemOrDefault === 'number' ? itemOrDefault : 0;
			const missing = typeof itemOrDefault === 'number' ? fallback : itemOrDefault;
			return read(name, item) ?? missing;
		},
		getCurrentNodeParameter: (name) => read(name, 0),
		getCredentials: async () => ({ baseUrl: 'https://crm.test/api/' }),
		getNode: () => ({ name: 'NetHunt CRM', type: 'netHunt', typeVersion: 1, parameters: {} }),
		getMode: () => mode,
		getWorkflow: () => ({ id: workflow }),
		getWorkflowStaticData: () => state,
		continueOnFail: () => tolerant,
		helpers: {
			httpRequestWithAuthentication: async (credential, options) => {
				requests.push({ credential, ...options });
				return typeof answer === 'function' ? answer(options) : answer;
			},
			returnJsonArray: (data) => [data].flat().map((json) => ({ json })),
			constructExecutionMetaData: (items, { itemData }) =>
				items.map((entry) => ({ ...entry, pairedItem: itemData })),
		},
	};
}

const execute = async (options) => {
	const n8n = context(options);
	const [items] = await new NetHunt().execute.call(n8n);
	return { items, requests: n8n.requests };
};

const FIELDS = [
	{ id: 'name', name: 'Name', valueType: 'STRING', multiValue: false },
	{ id: '1', name: 'Телефон', valueType: 'STRING', multiValue: true },
	{ id: '2', name: 'Сума', valueType: 'NUMBER', multiValue: false },
	{ id: '3', name: 'Оплатити до', valueType: 'DATE', multiValue: false },
	{ id: '4', name: 'Терміново', valueType: 'BOOLEAN', multiValue: false },
	{ id: '5', name: 'Зустріч', valueType: 'TIME', multiValue: false },
	{ id: '6', name: 'Компанія', valueType: 'RECORD', multiValue: false },
];
/** Describes the folder when it is asked for, and gives `answer` to everything else. */
const folderAnd =
	(answer = {}) =>
	(request) =>
		/\/folders\/[^/]+$/.test(request.url) ? { id: 'f', name: 'Угоди', fields: FIELDS } : answer;
const record = { resource: 'record', folderId: 'f' };

/** What was sent for these fields, after the folder was asked about its fields. */
const sent = async (operation, field) => {
	const { requests } = await execute({
		parameters: [{ ...record, operation, recordId: 'r1', fields: { field } }],
		answer: folderAnd(),
	});
	return requests.at(-1);
};

describe('NetHunt node', () => {
	it('writes every value the way NetHunt wants it', async () => {
		const { method, url, qs, body } = await sent('create', [
			{ name: 'Name', value: ' Три седани ' },
			{ name: 'Сума', value: '186 000,50' },
			{ name: 'Оплатити до', value: '2026-12-31' },
			{ name: 'Терміново', value: 'true' },
			{ name: 'Зустріч', value: '2026-12-21T12:00:00+02:00' },
			{ name: 'Компанія', value: '5f8a' },
			{ name: 'Телефон', value: '+380670001101' },
			{ name: 'Телефон', value: '+380670001102' },
		]);
		assert.equal(`${method} ${url}`, 'POST https://crm.test/api/folders/f/records');
		assert.deepEqual(qs, { fieldKeys: 'label' });
		assert.deepEqual(body.fields, {
			Name: 'Три седани',
			Сума: 186000.5,
			'Оплатити до': Date.UTC(2026, 11, 31),
			Терміново: true,
			Зустріч: Date.UTC(2026, 11, 21, 10),
			Компанія: '5f8a',
			Телефон: ['+380670001101', '+380670001102'],
		});
	});

	it('takes the day of a moment as it is written', async () => {
		const { body } = await sent('create', [
			{ name: 'Оплатити до', value: '2026-12-31T23:30:00+02:00' },
		]);
		assert.equal(body.fields['Оплатити до'], Date.UTC(2026, 11, 31));
	});

	it('clears a field that is given empty, but only in a record that is there', async () => {
		const empty = [{ name: 'Сума', value: '' }];
		const update = await sent('update', empty);
		assert.equal(
			`${update.method} ${update.url}`,
			'PATCH https://crm.test/api/folders/f/records/r1',
		);
		assert.deepEqual(update.body.fields, { Сума: null });
		assert.deepEqual((await sent('create', empty)).body.fields, {});
	});

	for (const [name, value, message] of [
		['Сума', 'багато', /Field "Сума" expects a number, not "багато"/],
		['Оплатити до', '31.12.2026', /expects a date such as 2026-12-31/],
		['Оплатити до', '2026-02-31', /expects a date/],
		['Оплатити до', '2026-13-01', /expects a date/],
		['Терміново', 'так', /expects true or false/],
		['Зустріч', 'завтра', /expects a date with a time/],
		['Стадія', 'Нова', /The folder has no field "Стадія"/],
	]) {
		it(`refuses ${name} = ${value} before anything is sent`, async () => {
			const n8n = context({
				parameters: [{ ...record, operation: 'create', fields: { field: [{ name, value }] } }],
				answer: folderAnd(),
			});
			await assert.rejects(new NetHunt().execute.call(n8n), message);
			assert.equal(n8n.requests.length, 1);
		});
	}

	it('refuses two values for a field that holds one', async () => {
		const twice = [
			{ name: 'Сума', value: '1' },
			{ name: 'Сума', value: '2' },
		];
		await assert.rejects(sent('create', twice), /holds a single value, and it was given twice/);
	});

	it('finds records by a field, and asks about the folder once for all the items', async () => {
		const find = {
			...record,
			operation: 'find',
			fieldName: 'Телефон',
			value: '0670001101',
			limit: 1,
		};
		const { items, requests } = await execute({
			parameters: [find, find],
			answer: folderAnd({ records: [{ id: 'r1' }, { id: 'r2' }] }),
		});
		assert.equal(requests.length, 3);
		assert.equal(requests[1].url, 'https://crm.test/api/folders/f/records/filter');
		assert.deepEqual(requests[1].qs, { fieldKeys: 'label', limit: 1 });
		assert.deepEqual(requests[1].body, { filter: { Телефон: { _eq: '0670001101' } } });
		assert.deepEqual(
			items.map(({ json, pairedItem }) => [json.id, pairedItem.item]),
			[
				['r1', 0],
				['r2', 0],
				['r1', 1],
				['r2', 1],
			],
		);
	});

	it('searches by text for as many records as NetHunt allows', async () => {
		const { requests } = await execute({
			parameters: [{ ...record, operation: 'search', text: 'седан', limit: 500 }],
			answer: { records: [] },
		});
		assert.deepEqual(requests[0].qs, { fieldKeys: 'label', text: 'седан', limit: 100 });
	});

	it('sends the start of a call in UTC, its length in milliseconds, and nothing empty', async () => {
		const callLog = {
			...record,
			resource: 'callLog',
			operation: 'create',
			recordId: 'r1',
			text: 'Дзвінок',
		};
		const { requests } = await execute({
			parameters: [
				{ ...callLog, additionalFields: { time: '2026-12-21T12:00:00+02:00', duration: 61.5 } },
				callLog,
			],
		});
		assert.equal(requests[0].url, 'https://crm.test/api/folders/f/records/r1/timeline/calls');
		assert.deepEqual(requests[0].body, {
			text: 'Дзвінок',
			time: '2026-12-21T10:00:00.000Z',
			duration: 61_500,
		});
		assert.deepEqual(requests[1].body, { text: 'Дзвінок' });
	});

	it('goes on with the other items when it may', async () => {
		const comment = { ...record, resource: 'comment', operation: 'create', text: 'x' };
		const { items } = await execute({
			parameters: [
				{ ...comment, recordId: 'bad/id' },
				{ ...comment, recordId: 'good' },
			],
			tolerant: true,
			answer: ({ url }) => {
				if (url.includes('bad%2Fid'))
					throw Object.assign(new Error('no such record'), { httpCode: '404' });
				return { id: 'c1' };
			},
		});
		assert.ok(items[0].json.error);
		assert.deepEqual(items[0].pairedItem, { item: 0 });
		assert.deepEqual(items[1].json, { id: 'c1' });
	});

	it('does not wait for ever for an answer', async () => {
		const { requests } = await execute({
			parameters: [{ ...record, operation: 'find', fieldName: 'Name', value: 'x', limit: 1 }],
			answer: folderAnd({ records: [] }),
		});
		assert.deepEqual(
			requests.map(({ timeout }) => timeout),
			[20_000, 20_000],
		);
	});

	it('lists folders and fields to choose from', async () => {
		const { loadOptions } = new NetHunt().methods;
		const folders = context({ answer: [{ id: 'f1', name: 'Угоди' }] });
		assert.deepEqual(await loadOptions.getFolders.call(folders), [{ name: 'Угоди', value: 'f1' }]);
		const some = context({ parameters: [{ folderId: 'f' }], answer: folderAnd() });
		assert.equal((await loadOptions.getFields.call(some)).length, FIELDS.length);
		const none = context({ parameters: [{ folderId: '' }] });
		assert.deepEqual(await loadOptions.getFields.call(none), []);
		assert.equal(none.requests.length, 0);
	});
});

describe('NetHunt trigger', () => {
	const poll = async (n8n) =>
		(await new NetHuntTrigger().poll.call(n8n))?.[0].map(({ json }) => json) ?? [];
	const ids = async (n8n) => (await poll(n8n)).map(({ id }) => id);
	const ago = (ms) => Date.now() - ms;
	const entry = (id, createdAt, updatedAt = createdAt) => ({ id, createdAt, updatedAt });
	const trigger = { event: 'recordCreated', folderId: 'f1' };

	it('starts from now, then gives every new record once', async () => {
		let records = [entry('old', ago(60_000))];
		const n8n = context({ parameters: [trigger], answer: () => ({ records }) });
		assert.deepEqual(await ids(n8n), []);
		assert.equal(n8n.requests.length, 0, 'the first poll only remembers the time');

		records = [...records, entry('new', ago(-1000))];
		assert.deepEqual(await ids(n8n), ['new']);
		records = [...records, entry('late', ago(30_000))]; // saved just before the last poll
		assert.deepEqual(await ids(n8n), ['late']);
		assert.deepEqual(await ids(n8n), []);
	});

	it('does not take an old record that was changed for a new one', async () => {
		const n8n = context({
			parameters: [trigger],
			answer: { records: [entry('old', ago(86_400_000), ago(1000)), entry('new', ago(1000))] },
			state: { polledAt: new Date(ago(300_000)).toISOString(), seen: [] },
		});
		assert.deepEqual(await ids(n8n), ['new']);
	});

	it('misses nothing between switching on and the first scheduled poll', async () => {
		// n8n keeps nothing from the poll at activation, so the next one gets an empty state.
		const shared = { parameters: [trigger], workflow: 'w1' };
		assert.deepEqual(await ids(context(shared)), []);
		await new Promise((resolve) => setTimeout(resolve, 20));
		const answer = { records: [entry('before', ago(60_000)), entry('between', ago(0))] };
		const first = context({ ...shared, answer });
		assert.deepEqual(await ids(first), ['between']);
		assert.deepEqual(await ids(context({ ...shared, answer, state: first.state })), []);
	});

	it('gives a record again when it changes again', async () => {
		let records = [entry('r', 1, ago(1000))];
		const n8n = context({
			parameters: [{ event: 'recordUpdated', folderId: 'f1' }],
			answer: () => ({ records }),
			state: { polledAt: new Date(ago(5000)).toISOString(), seen: [] },
		});
		assert.deepEqual(await ids(n8n), ['r']);
		assert.deepEqual(await ids(n8n), []);
		records = [entry('r', 1, ago(0))];
		assert.deepEqual(await ids(n8n), ['r']);
	});

	it('reads the whole list, page after page', async () => {
		const polledAt = new Date(ago(300_000)).toISOString();
		const pages = {
			[new Date(Date.parse(polledAt) - 120_000).toISOString()]: {
				records: [entry('a', ago(1000))],
				nextSince: 'token',
			},
			token: { records: [entry('b', ago(500))] },
		};
		const n8n = context({
			parameters: [trigger],
			answer: ({ qs }) => pages[qs.since],
			state: { polledAt, seen: [] },
		});
		assert.deepEqual(await ids(n8n), ['a', 'b']);
	});

	it('tells what was changed, and only about the fields that matter', async () => {
		const events = [
			{ id: 'e2', time: ago(1000), changes: { Стадія: { old: 'Нова', new: 'Оплачено' } } },
			{ id: 'e1', time: ago(2000), changes: { Менеджер: { new: 'a@b.c' } } },
		];
		const n8n = context({
			parameters: [
				{ event: 'recordChanged', folderId: 'f1', options: { fieldNames: ['Стадія', 'Сума'] } },
			],
			answer: { events },
			state: { polledAt: new Date(ago(60_000)).toISOString(), seen: [] },
		});
		assert.deepEqual(await ids(n8n), ['e2']);
		assert.equal(n8n.requests[0].url, 'https://crm.test/api/folders/f1/timeline');
		assert.equal(n8n.requests[0].qs.types, 'record_updated');
	});

	it('finds a call that was logged hours after it began', async () => {
		let events = [];
		const n8n = context({
			parameters: [{ event: 'callLogCreated', folderId: 'f1' }],
			answer: () => ({ events }),
			state: { polledAt: new Date(ago(60_000)).toISOString(), seen: [] },
		});
		assert.deepEqual(await ids(n8n), []);
		events = [{ id: 'c1', time: ago(3 * 3_600_000) }];
		assert.deepEqual(await ids(n8n), ['c1']);
		assert.deepEqual(await ids(n8n), []);
		const asked = Date.now() - Date.parse(n8n.requests.at(-1).qs.from);
		assert.ok(asked > 86_300_000 && asked < 86_500_000, 'it looks back a day');
	});

	it('shows an example while the workflow is being built', async () => {
		const answer = { records: [entry('r', ago(0))] };
		const n8n = context({ parameters: [trigger], answer, mode: 'manual' });
		assert.deepEqual(await ids(n8n), ['r']);
		assert.equal(n8n.requests[0].qs.limit, 1);
		const empty = context({ parameters: [trigger], answer: { records: [] }, mode: 'manual' });
		await assert.rejects(poll(empty), /There is nothing to show yet/);
	});
});

it('signs in with the token, which is hidden on the screen', () => {
	const { authenticate, properties } = new NetHuntApi();
	assert.deepEqual(authenticate.properties, {
		headers: { Authorization: '=Bearer {{$credentials.apiToken}}' },
	});
	const token = properties.find(({ name }) => name === 'apiToken');
	assert.equal(token.typeOptions.password, true);
});
