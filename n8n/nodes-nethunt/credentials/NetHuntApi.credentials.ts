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

	documentationUrl = 'https://help.nethunt.com/en/articles/4260105-where-to-get-nethunt-api-key';

	properties: INodeProperties[] = [
		{
			displayName: 'Email',
			name: 'email',
			type: 'string',
			placeholder: 'name@email.com',
			default: '',
			required: true,
			description: 'The email address you sign in to NetHunt with',
		},
		{
			displayName: 'API Key',
			name: 'apiKey',
			type: 'string',
			typeOptions: { password: true },
			default: '',
			required: true,
			description: 'Found in NetHunt under Settings, in the API key section',
		},
		{
			displayName: 'Base URL',
			name: 'baseUrl',
			type: 'string',
			default: 'https://nethunt.com/api/v1/zapier',
			required: true,
			description: 'Change it only to test against a stand-in for NetHunt',
		},
	];

	authenticate: IAuthenticateGeneric = {
		type: 'generic',
		properties: {
			auth: {
				username: '={{$credentials.email}}',
				password: '={{$credentials.apiKey}}',
			},
		},
	};

	test: ICredentialTestRequest = {
		request: {
			baseURL: '={{$credentials.baseUrl}}',
			url: '/triggers/auth-test',
		},
	};
}
