import type {
	IDataObject,
	INodeExecutionData,
	INodeType,
	INodeTypeDescription,
	IPollFunctions,
} from 'n8n-workflow';
import { NodeConnectionTypes, NodeOperationError } from 'n8n-workflow';

import { folder } from './description';
import {
	BY_NAME,
	getFields,
	getFolders,
	inFolder,
	netHuntPages,
	netHuntRequest,
} from './transport';

const MINUTE = 60_000;
const DAY = 24 * 60 * MINUTE;
const SAMPLE_DAYS = 30;

type Event = {
	/** The kind of entry in a folder's timeline. Without one, the records themselves are read. */
	timeline?: string;
	/** When it happened, which decides whether it is new on the first poll. */
	at: (item: IDataObject) => unknown;
	/** What tells one event from another. */
	key: (item: IDataObject) => string;
	/**
	 * How far back every poll looks, so an event saved a moment too late is not lost. Calls are
	 * listed by the time they began, and may be logged long after that.
	 */
	overlap: number;
};

const byId = (item: IDataObject) => String(item.id);
const EVENTS: Record<string, Event> = {
	callLogCreated: { timeline: 'call', at: ({ time }) => time, key: byId, overlap: DAY },
	commentCreated: { timeline: 'comment', at: ({ time }) => time, key: byId, overlap: 2 * MINUTE },
	fileAdded: { timeline: 'file', at: ({ time }) => time, key: byId, overlap: 2 * MINUTE },
	recordChanged: {
		timeline: 'record_updated',
		at: ({ time }) => time,
		key: byId,
		overlap: 2 * MINUTE,
	},
	// Asked for by the last change, and so told from the others by the moment of creation.
	recordCreated: { at: ({ createdAt }) => createdAt, key: byId, overlap: 2 * MINUTE },
	recordUpdated: {
		at: ({ updatedAt }) => updatedAt,
		key: (item) => `${item.id} ${item.updatedAt}`,
		overlap: 2 * MINUTE,
	},
};

type State = { polledAt?: string; seen?: string[] };

/**
 * n8n polls once when a workflow is switched on, and since 2.x drops what that poll stores. The
 * time is kept here, so the first scheduled poll, perhaps an hour later, knows where to start.
 */
const switchedOnAt = new Map<string, string>();

export class NetHuntTrigger implements INodeType {
	description: INodeTypeDescription = {
		displayName: 'NetHunt CRM Trigger',
		name: 'netHuntTrigger',
		icon: { light: 'file:../../icons/nethunt.svg', dark: 'file:../../icons/nethunt.dark.svg' },
		group: ['trigger'],
		version: 1,
		subtitle: '={{ $parameter["event"] }}',
		description: 'Starts the workflow when something changes in NetHunt CRM',
		defaults: { name: 'NetHunt CRM Trigger' },
		polling: true,
		inputs: [],
		outputs: [NodeConnectionTypes.Main],
		credentials: [{ name: 'netHuntApi', required: true }],
		properties: [
			{
				displayName:
					"Every poll uses at least one of your workspace's NetHunt API requests: once a minute is about 10,000 a week",
				name: 'notice',
				type: 'notice',
				default: '',
			},
			{
				displayName: 'Event',
				name: 'event',
				type: 'options',
				noDataExpression: true,
				options: [
					{ name: 'Call Log Created', value: 'callLogCreated' },
					{ name: 'Comment Created', value: 'commentCreated' },
					{ name: 'File Added', value: 'fileAdded' },
					{
						name: 'Record Changed',
						value: 'recordChanged',
						description: 'Gives what was changed, from what to what, and who did it',
					},
					{ name: 'Record Created', value: 'recordCreated', description: 'Gives the record' },
					{
						name: 'Record Updated',
						value: 'recordUpdated',
						description: 'Gives the record as it is now, also when it is new',
					},
				],
				default: 'recordCreated',
			},
			folder,
			{
				displayName: 'Options',
				name: 'options',
				type: 'collection',
				placeholder: 'Add option',
				default: {},
				displayOptions: { show: { event: ['recordChanged'] } },
				options: [
					{
						displayName: 'Field Names or IDs',
						name: 'fieldNames',
						type: 'multiOptions',
						typeOptions: { loadOptionsMethod: 'getFields', loadOptionsDependsOn: ['folderId'] },
						default: [],
						description:
							'Only changes of these fields count. Choose from the list, or specify IDs using an <a href="https://docs.n8n.io/code/expressions/">expression</a>.',
					},
				],
			},
		],
	};

	methods = { loadOptions: { getFolders, getFields } };

	async poll(this: IPollFunctions): Promise<INodeExecutionData[][] | null> {
		const event = EVENTS[this.getNodeParameter('event') as string];
		if (!event) throw new NodeOperationError(this.getNode(), 'Choose an event');
		const fieldNames = this.getNodeParameter('options.fieldNames', []) as string[];
		const matters = ({ changes }: IDataObject) =>
			!fieldNames.length || fieldNames.some((name) => name in ((changes ?? {}) as IDataObject));

		const now = new Date();
		if (this.getMode() === 'manual') {
			const sample = await readSample.call(
				this,
				event,
				new Date(now.getTime() - SAMPLE_DAYS * DAY),
			);
			if (sample) return [this.helpers.returnJsonArray(sample)];
			throw new NodeOperationError(this.getNode(), 'There is nothing to show yet', {
				description: `Nothing like this happened in the folder in the last ${SAMPLE_DAYS} days`,
			});
		}

		const state = this.getWorkflowStaticData('node') as State;
		const key = `${this.getWorkflow().id} ${this.getNode().name}`;
		const polledAt = state.polledAt ?? switchedOnAt.get(key);
		if (!polledAt) {
			switchedOnAt.set(key, now.toISOString());
			state.polledAt = now.toISOString();
			return null; // only what happens from now on starts the workflow
		}
		switchedOnAt.delete(key);
		const started = Date.parse(polledAt);
		const since = new Date(started - event.overlap);
		const [path, qs] = where(event, this.getNodeParameter('folderId') as string, since);
		const items = await netHuntPages.call(this, event.timeline ? 'events' : 'records', path, qs);
		const seen = new Set(state.seen);
		// On the first real poll the overlap reaches back before the workflow was switched on.
		const isOlder = (item: IDataObject) =>
			Number(event.at(item)) < (state.seen === undefined ? started : since.getTime());
		const fresh = items.filter(
			(item) => !seen.has(event.key(item)) && !isOlder(item) && matters(item),
		);
		state.seen = items.map(event.key);
		state.polledAt = now.toISOString();
		return fresh.length ? [this.helpers.returnJsonArray(fresh)] : null;
	}
}

function where(event: Event, folderId: string, since: Date): [string, IDataObject] {
	const from = since.toISOString();
	const qs = { ...BY_NAME, limit: 1000 };
	return event.timeline
		? [inFolder(folderId, 'timeline'), { ...qs, types: event.timeline, from }]
		: [inFolder(folderId, 'records'), { ...qs, since: from }];
}

async function readSample(
	this: IPollFunctions,
	event: Event,
	since: Date,
): Promise<IDataObject | undefined> {
	const [path, qs] = where(event, this.getNodeParameter('folderId') as string, since);
	const page = await netHuntRequest.call(this, 'GET', path, { ...qs, limit: 1 });
	return ((page.events ?? page.records) as IDataObject[])[0];
}
