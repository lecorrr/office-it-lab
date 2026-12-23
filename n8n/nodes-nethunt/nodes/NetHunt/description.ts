import type { INodeProperties } from 'n8n-workflow';

const fieldName: INodeProperties = {
	displayName: 'Field Name or ID',
	name: 'name',
	type: 'options',
	typeOptions: { loadOptionsMethod: 'getFields', loadOptionsDependsOn: ['folderId'] },
	default: '',
	description:
		'Choose from the list, or specify an ID using an <a href="https://docs.n8n.io/code/expressions/">expression</a>',
};

const fieldValue: INodeProperties = {
	displayName: 'Value',
	name: 'value',
	type: 'string',
	default: '',
	description:
		'A date as 2026-12-31, a linked record as its ID. A field that holds several values can be added several times.',
};

export const folder: INodeProperties = {
	displayName: 'Folder Name or ID',
	name: 'folderId',
	type: 'options',
	typeOptions: { loadOptionsMethod: 'getFolders' },
	default: '',
	required: true,
	description:
		'Choose from the list, or specify an ID using an <a href="https://docs.n8n.io/code/expressions/">expression</a>',
};

const recordId: INodeProperties = {
	displayName: 'Record ID',
	name: 'recordId',
	type: 'string',
	default: '',
	required: true,
};

export const properties: INodeProperties[] = [
	{
		displayName: 'Resource',
		name: 'resource',
		type: 'options',
		noDataExpression: true,
		options: [
			{ name: 'Call Log', value: 'callLog' },
			{ name: 'Comment', value: 'comment' },
			{ name: 'Folder', value: 'folder' },
			{ name: 'Record', value: 'record' },
		],
		default: 'record',
	},
	{
		displayName: 'Operation',
		name: 'operation',
		type: 'options',
		noDataExpression: true,
		displayOptions: { show: { resource: ['record'] } },
		options: [
			{ name: 'Create', value: 'create', action: 'Create a record' },
			{ name: 'Delete', value: 'delete', action: 'Delete a record' },
			{
				name: 'Find',
				value: 'find',
				action: 'Find records by a field',
				description:
					'Records with a certain value in a field. A phone matches however it is written.',
			},
			{ name: 'Get', value: 'get', action: 'Get a record' },
			{
				name: 'Search',
				value: 'search',
				action: 'Search for records by text',
				description: 'The best matches among all the fields first, up to 100',
			},
			{ name: 'Update', value: 'update', action: 'Update a record' },
		],
		default: 'create',
	},
	{
		displayName: 'Operation',
		name: 'operation',
		type: 'options',
		noDataExpression: true,
		displayOptions: { show: { resource: ['comment', 'callLog'] } },
		options: [{ name: 'Create', value: 'create', action: 'Create' }],
		default: 'create',
	},
	{
		displayName: 'Operation',
		name: 'operation',
		type: 'options',
		noDataExpression: true,
		displayOptions: { show: { resource: ['folder'] } },
		options: [
			{ name: 'Get Fields', value: 'getFields', action: 'Get the fields of a folder' },
			{ name: 'Get Many', value: 'getAll', action: 'Get many folders' },
		],
		default: 'getAll',
	},
	{ ...folder, displayOptions: { show: { resource: ['record', 'comment', 'callLog'] } } },
	{ ...folder, displayOptions: { show: { resource: ['folder'], operation: ['getFields'] } } },
	{
		...recordId,
		displayOptions: { show: { resource: ['record'], operation: ['delete', 'get', 'update'] } },
	},
	{ ...recordId, displayOptions: { show: { resource: ['comment', 'callLog'] } } },
	{
		...fieldName,
		name: 'fieldName',
		required: true,
		displayOptions: { show: { resource: ['record'], operation: ['find'] } },
	},
	{
		displayName: 'Value',
		name: 'value',
		type: 'string',
		default: '',
		required: true,
		description: 'What the field has to hold: a date as 2026-12-31, a linked record as its ID',
		displayOptions: { show: { resource: ['record'], operation: ['find'] } },
	},
	{
		displayName: 'Text',
		name: 'text',
		type: 'string',
		default: '',
		required: true,
		displayOptions: { show: { resource: ['record'], operation: ['search'] } },
	},
	{
		displayName: 'Limit',
		name: 'limit',
		type: 'number',
		typeOptions: { minValue: 1, maxValue: 1000 },
		default: 50,
		description: 'Max number of results to return',
		displayOptions: { show: { resource: ['record'], operation: ['find', 'search'] } },
	},
	{
		displayName: 'Fields',
		name: 'fields',
		type: 'fixedCollection',
		typeOptions: { multipleValues: true },
		placeholder: 'Add Field',
		default: {},
		description: 'When a record is updated, an empty value clears the field',
		displayOptions: { show: { resource: ['record'], operation: ['create', 'update'] } },
		options: [{ displayName: 'Field', name: 'field', values: [fieldName, fieldValue] }],
	},
	{
		displayName: 'Text',
		name: 'text',
		type: 'string',
		typeOptions: { rows: 3 },
		default: '',
		required: true,
		displayOptions: { show: { resource: ['comment', 'callLog'] } },
	},
	{
		displayName: 'Additional Fields',
		name: 'additionalFields',
		type: 'collection',
		placeholder: 'Add Field',
		default: {},
		displayOptions: { show: { resource: ['callLog'] } },
		options: [
			{
				displayName: 'Duration (Seconds)',
				name: 'duration',
				type: 'number',
				typeOptions: { minValue: 0 },
				default: 0,
			},
			{
				displayName: 'Start Time',
				name: 'time',
				type: 'dateTime',
				default: '',
				description: 'When the call started. NetHunt takes the current time when it is empty.',
			},
		],
	},
];
