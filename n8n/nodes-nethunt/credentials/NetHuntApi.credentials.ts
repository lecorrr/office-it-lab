import type {
	IAuthenticateGeneric,
	Icon,
	ICredentialTestRequest,
	ICredentialType,
	INodeProperties,
} from 'n8n-workflow';

export class NetHuntApi implements ICredentialType {
	name = 'netHuntApi';

	displayName = 'NetHunt API';

	icon: Icon = { light: 'file:../icons/nethunt.svg', dark: 'file:../icons/nethunt.dark.svg' };

	documentationUrl = 'https://nethunt.com/api/docs';

	properties: INodeProperties[] = [
		{
			displayName: 'API Token',
			name: 'apiToken',
			type: 'string',
			typeOptions: { password: true },
			placeholder: 'nh_live_…',
			default: '',
			required: true,
			description:
				'Made in NetHunt under Settings, API & MCP. Keys for Zapier and Make do not fit.',
		},
		{
			displayName: 'Base URL',
			name: 'baseUrl',
			type: 'string',
			default: 'https://nethunt.com/api/v2',
			required: true,
			description: 'Change it only to test against a stand-in for NetHunt',
		},
	];

	authenticate: IAuthenticateGeneric = {
		type: 'generic',
		properties: { headers: { Authorization: '=Bearer {{$credentials.apiToken}}' } },
	};

	test: ICredentialTestRequest = {
		request: { baseURL: '={{$credentials.baseUrl}}', url: '/folders' },
	};
}
