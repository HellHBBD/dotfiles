return {
	{
		'scalameta/nvim-metals',
		ft = { 'scala', 'sbt', 'java' },
		opts = function()
			local config = require('metals').bare_config()
			return config
		end,
		config = function(self, config)
			local group = vim.api.nvim_create_augroup('nvim-metals', { clear = true })

			vim.api.nvim_create_autocmd('FileType', {
				pattern = self.ft,
				callback = function()
					require('metals').initialize_or_attach(config)
				end,
				group = group,
			})
		end,
	},
}
