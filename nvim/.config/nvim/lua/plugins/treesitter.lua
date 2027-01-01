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
		if vim.fn.has('win32') == 1 and vim.fn.executable('tree-sitter') == 0 then
			vim.notify(
				'Tree-sitter parsers not installed: tree-sitter is not in PATH',
				vim.log.levels.WARN
			)
		else
			treesitter.install(parsers)
		end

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
