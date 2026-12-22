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

describe('NetHunt node', () => {
	it('creates a record, with several values for a field that is given twice', async () => {
		const field = [
			{ name: 'Name', value: 'Автодім' },
			{ name: 'Телефон', value: '+380670001101' },
			{ name: 'Телефон', value: '+380670001102' },
		];
		const { requests } = await execute({
			parameters: [
				{
					resource: 'record',
					operation: 'create',
					folderId: 'a/b',
					timeZone: 'Europe/Kyiv',
					fields: { field },
				},
			],
		});
		assert.equal(requests[0].method, 'POST');
		assert.equal(requests[0].url, 'https://crm.test/api/actions/create-record/a%2Fb');
		assert.deepEqual(requests[0].body, {
			timeZone: 'Europe/Kyiv',
			fields: { Name: 'Автодім', Телефон: ['+380670001101', '+380670001102'] },
		});
	});

	it('turns changes into field actions', async () => {
		const change = [
			{ name: 'Стадія', change: 'replace', value: 'Оплачено' },
			{ name: 'Теги', change: 'add', value: 'vip' },
			{ name: 'Теги', change: 'remove', value: 'новий' },
		];
		const { requests } = await execute({
			parameters: [
				{ resource: 'record', operation: 'update', recordId: 'r1', changes: { change } },
			],
		});
		assert.deepEqual(requests[0].body.fieldActions, {
			Стадія: { overwrite: true, add: 'Оплачено' },
			Теги: { add: 'vip', remove: 'новий' },
		});
	});

	it('refuses to replace a field and remove from it at once', async () => {
		const change = [
			{ name: 'Теги', change: 'replace', value: 'a' },
			{ name: 'Теги', change: 'remove', value: 'b' },
		];
		const parameters = [
			{ resource: 'record', operation: 'update', recordId: 'r1', changes: { change } },
		];
		await assert.rejects(execute({ parameters }), /cannot be replaced and have values removed/);
	});

	it('asks for as many search results as it was told to', async () => {
		const { items, requests } = await execute({
			parameters: [
				{ resource: 'record', operation: 'search', folderId: 'f', query: 'Name:А', limit: 5 },
			],
			answer: [{ recordId: '1' }, { recordId: '2' }],
		});
		assert.deepEqual(requests[0].qs, { query: 'Name:А', limit: 5 });
		assert.equal(items.length, 2);
	});

	it('sends the start of a call in UTC and leaves out what is empty', async () => {
		const callLog = { resource: 'callLog', operation: 'create', recordId: 'r1', text: 'Дзвінок' };
		const { requests } = await execute({
			parameters: [
				{ ...callLog, additionalFields: { time: '2026-12-21T12:00:00+02:00', duration: 0 } },
				callLog,
			],
		});
		assert.deepEqual(requests[0].body, {
			text: 'Дзвінок',
			time: '2026-12-21T10:00:00.000Z',
			duration: 0,
		});
		assert.deepEqual(requests[1].body, { text: 'Дзвінок' });
	});

	it('goes on with the other items when it may', async () => {
		const comment = { resource: 'comment', operation: 'create', text: 'x' };
		const { items } = await execute({
			parameters: [
				{ ...comment, recordId: 'bad' },
				{ ...comment, recordId: 'good' },
			],
			tolerant: true,
			answer: ({ url }) => {
				if (url.endsWith('bad'))
					throw Object.assign(new Error('no such record'), { httpCode: '404' });
				return { commentId: 'c1' };
			},
		});
		assert.ok(items[0].json.error);
		assert.deepEqual(items[0].pairedItem, { item: 0 });
		assert.deepEqual(items[1].json, { commentId: 'c1' });
	});

	it('lists folders and fields to choose from', async () => {
		const { loadOptions } = new NetHunt().methods;
		const folders = context({ answer: [{ id: 'f1', name: 'Угоди' }] });
		assert.deepEqual(await loadOptions.getFolders.call(folders), [{ name: 'Угоди', value: 'f1' }]);
		const none = context({ parameters: [{ folderId: '' }] });
		assert.deepEqual(await loadOptions.getFields.call(none), []);
		assert.equal(none.requests.length, 0);
	});
});

describe('NetHunt trigger', () => {
	const poll = async (n8n) =>
		(await new NetHuntTrigger().poll.call(n8n))?.[0].map(({ json }) => json) ?? [];
	const record = (recordId, ageMs, more = {}) => {
		const createdAt = new Date(Date.now() - ageMs).toISOString();
		return { id: String(Math.random()), recordId, createdAt, updatedAt: createdAt, ...more };
	};
	const trigger = { event: 'recordCreated', folderId: 'f1' };

	it('starts from now, then gives every new record once', async () => {
		let answer = [record('old', 60_000)];
		const n8n = context({ parameters: [trigger], answer: () => answer });
		assert.deepEqual(await poll(n8n), []);
		assert.equal(n8n.requests.length, 0, 'the first poll only remembers the time');

		answer = [record('old', 60_000), record('new', -1000)];
		assert.deepEqual(
			(await poll(n8n)).map(({ recordId }) => recordId),
			['new'],
		);
		answer = [...answer, record('late', 30_000)]; // saved just before the last poll, shown after it
		assert.deepEqual(
			(await poll(n8n)).map(({ recordId }) => recordId),
			['late'],
		);
		assert.deepEqual(await poll(n8n), []);
	});

	it('misses nothing between switching on and the first scheduled poll', async () => {
		// n8n keeps nothing from the poll at activation, so the next one gets an empty state.
		const shared = { parameters: [trigger], workflow: 'w1' };
		assert.deepEqual(await poll(context(shared)), []);
		await new Promise((resolve) => setTimeout(resolve, 20));
		const answer = [record('before', 60_000), record('between', 0)];
		const first = context({ ...shared, answer });
		assert.deepEqual(
			(await poll(first)).map(({ recordId }) => recordId),
			['between'],
		);
		assert.deepEqual(await poll(context({ ...shared, answer, state: first.state })), []);
	});

	it('asks again for the last two minutes', async () => {
		const polledAt = new Date(Date.now() - 300_000).toISOString();
		const n8n = context({ parameters: [trigger], answer: [], state: { polledAt, seen: [] } });
		await poll(n8n);
		assert.equal(Date.parse(n8n.requests[0].qs.since), Date.parse(polledAt) - 120_000);
	});

	it('gives a record again when it changes again', async () => {
		const first = record('r', 0, { updatedAt: '2026-12-21T10:00:00.000Z' });
		let answer = [first];
		const n8n = context({
			parameters: [
				{ event: 'recordUpdated', folderId: 'f1', options: { fieldNames: ['Стадія', 'Сума'] } },
			],
			answer: () => answer,
			state: { polledAt: '2026-12-21T09:59:00.000Z', seen: [] },
		});
		assert.equal((await poll(n8n)).length, 1);
		assert.deepEqual(n8n.requests[0].qs.fieldName, ['Стадія', 'Сума']);
		answer = [{ ...first, updatedAt: '2026-12-21T10:01:00.000Z' }];
		assert.equal((await poll(n8n)).length, 1);
	});

	it('shows an example while the workflow is being built', async () => {
		const n8n = context({ parameters: [trigger], answer: [record('r', 0)], mode: 'manual' });
		assert.equal((await poll(n8n)).length, 1);
		assert.equal(n8n.requests[0].qs.limit, 1);
		const empty = context({ parameters: [trigger], answer: [], mode: 'manual' });
		await assert.rejects(poll(empty), /There is nothing to show yet/);
	});
});

it('signs in with the email and the key', () => {
	const { authenticate, properties } = new NetHuntApi();
	assert.deepEqual(authenticate.properties.auth, {
		username: '={{$credentials.email}}',
		password: '={{$credentials.apiKey}}',
	});
	const key = properties.find(({ name }) => name === 'apiKey');
	assert.equal(key.typeOptions.password, true);
});
