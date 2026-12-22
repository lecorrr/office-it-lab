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
	description: 'Add the same field again to give it one more value',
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
			{ name: 'Get', value: 'get', action: 'Get a record' },
			{ name: 'Search', value: 'search', action: 'Search for records' },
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
	{
		...folder,
		displayOptions: {
			show: { resource: ['record'], operation: ['create', 'get', 'search', 'update'] },
		},
	},
	{ ...folder, displayOptions: { show: { resource: ['folder'], operation: ['getFields'] } } },
	{
		...recordId,
		displayOptions: { show: { resource: ['record'], operation: ['delete', 'get', 'update'] } },
	},
	{ ...recordId, displayOptions: { show: { resource: ['comment', 'callLog'] } } },
	{
		displayName: 'Query',
		name: 'query',
		type: 'string',
		default: '',
		required: true,
		placeholder: 'e.g. Name:Doe',
		description:
			'Uses NetHunt\'s <a href="https://help.nethunt.com/en/articles/2534596-how-to-use-advanced-search">advanced search</a> syntax',
		displayOptions: { show: { resource: ['record'], operation: ['search'] } },
	},
	{
		displayName: 'Limit',
		name: 'limit',
		type: 'number',
		typeOptions: { minValue: 1 },
		default: 50,
		description: 'Max number of results to return',
		displayOptions: { show: { resource: ['record'], operation: ['search'] } },
	},
	{
		displayName: 'Time Zone',
		name: 'timeZone',
		type: 'string',
		default: '={{ $now.zoneName }}',
		required: true,
		placeholder: 'e.g. Europe/Kyiv',
		description: 'How NetHunt should read the dates in the fields',
		displayOptions: { show: { resource: ['record'], operation: ['create'] } },
	},
	{
		displayName: 'Fields',
		name: 'fields',
		type: 'fixedCollection',
		typeOptions: { multipleValues: true },
		placeholder: 'Add Field',
		default: {},
		displayOptions: { show: { resource: ['record'], operation: ['create'] } },
		options: [{ displayName: 'Field', name: 'field', values: [fieldName, fieldValue] }],
	},
	{
		displayName: 'Changes',
		name: 'changes',
		type: 'fixedCollection',
		typeOptions: { multipleValues: true },
		placeholder: 'Add Change',
		default: {},
		displayOptions: { show: { resource: ['record'], operation: ['update'] } },
		options: [
			{
				displayName: 'Change',
				name: 'change',
				values: [
					fieldName,
					{
						displayName: 'Change',
						name: 'change',
						type: 'options',
						options: [
							{ name: 'Add a Value', value: 'add' },
							{ name: 'Remove a Value', value: 'remove' },
							{ name: 'Replace All Values', value: 'replace' },
						],
						default: 'replace',
					},
					fieldValue,
				],
			},
		],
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
				displayName: 'Duration (Minutes)',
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
