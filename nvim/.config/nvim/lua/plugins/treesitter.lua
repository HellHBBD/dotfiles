return {
	'nvim-treesitter/nvim-treesitter',
	branch = 'main',
	lazy = false,
	build = ':TSUpdate',

	config = function()
		local treesitter = require('nvim-treesitter')

		-- Parsers to install
		local parsers = {
			'bash',
			'c',
			'diff',
			'html',
			'lua',
			'luadoc',
			'markdown',
			'markdown_inline',
			'query',
			'vim',
			'vimdoc',
			'rust',
			'python',
		}

		-- Install missing parsers
		treesitter.install(parsers)

		-- Enable Tree-sitter highlighting
		vim.api.nvim_create_autocmd('FileType', {
			pattern = {
				'bash',
				'c',
				'diff',
				'html',
				'lua',
				'luadoc',
				'markdown',
				'query',
				'vim',
				'vimdoc',
				'rust',
				'python',
			},
			callback = function(args)
				pcall(vim.treesitter.start, args.buf)
			end,
		})

		-- Tree-sitter indentation remains disabled
	end,
}
