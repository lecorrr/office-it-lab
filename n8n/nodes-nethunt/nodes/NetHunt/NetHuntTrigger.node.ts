import type {
	IDataObject,
	INodeExecutionData,
	INodeType,
	INodeTypeDescription,
	IPollFunctions,
} from 'n8n-workflow';
import { NodeConnectionTypes, NodeOperationError } from 'n8n-workflow';

import { folder } from './description';
import { getFields, getFolders, inPath, netHuntList } from './transport';

type Event = {
	path: string;
	/** What tells one event from another. NetHunt's own `id` is not documented to be stable. */
	key: (item: IDataObject) => string;
};

const EVENTS: Record<string, Event> = {
	callLogCreated: { path: 'new-call-log', key: (item) => String(item.callLogId) },
	commentCreated: { path: 'new-comment', key: (item) => String(item.commentId) },
	fileAdded: { path: 'new-gdrivefile', key: (item) => String(item.fileId) },
	recordChanged: { path: 'record-change', key: (item) => `${item.recordId} ${item.time}` },
	recordCreated: { path: 'new-record', key: (item) => String(item.recordId) },
	recordUpdated: { path: 'updated-record', key: (item) => `${item.recordId} ${item.updatedAt}` },
};

/** Asked for again on every poll, so an event saved a moment too late is not lost. */
const OVERLAP_MS = 2 * 60 * 1000;
const SAMPLE_DAYS = 30;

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
					"Every poll uses one of your plan's monthly NetHunt API calls: once a minute is about 43,000 a month",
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
						description: 'Every creation, change and deletion, with who did it and what changed',
					},
					{ name: 'Record Created', value: 'recordCreated' },
					{ name: 'Record Updated', value: 'recordUpdated' },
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
				displayOptions: { show: { event: ['recordChanged', 'recordUpdated'] } },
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
		const folderId = this.getNodeParameter('folderId') as string;
		if (!event) throw new NodeOperationError(this.getNode(), 'Choose an event');
		const fieldName = this.getNodeParameter('options.fieldNames', []) as string[];
		const fetch = async (since: Date, limit?: number) =>
			await netHuntList.call(this, `/triggers/${event.path}/${inPath(folderId)}`, {
				since: since.toISOString(),
				...(fieldName.length ? { fieldName } : {}),
				...(limit ? { limit } : {}),
			});

		const now = new Date();
		if (this.getMode() === 'manual') {
			const sample = await fetch(new Date(now.getTime() - SAMPLE_DAYS * 86_400_000), 1);
			if (sample.length) return [this.helpers.returnJsonArray(sample)];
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
		const items = await fetch(new Date(started - OVERLAP_MS));
		const seen = new Set(state.seen);
		const fresh = items.filter(
			(item) => !seen.has(event.key(item)) && !isOlder(item, started, state),
		);
		state.seen = items.map(event.key);
		state.polledAt = now.toISOString();
		return fresh.length ? [this.helpers.returnJsonArray(fresh)] : null;
	}
}

/** On the first real poll the overlap reaches back before the workflow was switched on. */
function isOlder(item: IDataObject, started: number, state: State): boolean {
	const moment = item.time ?? item.updatedAt ?? item.createdAt;
	return state.seen === undefined && Date.parse(String(moment)) < started;
}
