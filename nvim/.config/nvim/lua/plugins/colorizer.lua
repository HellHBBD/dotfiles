return {
	{
		'catgoose/nvim-colorizer.lua',
		event = 'BufReadPre',
		opts = {
			filetypes = { '*' }, -- Enable for all filetypes
		},
	},
}
